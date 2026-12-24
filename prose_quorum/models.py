"""Model list (agents.json): validate, edit, test, and check what this machine has.

One code path for the /models page (serve.py), the MCP tools (mcp_server.py) and `prose.py models|setup`.
Stdlib only. Keys are never read back: setup_status() only says whether one is present.

agents.json shape: {"_default": "<id>", "<id>": {label, cmd, mode?, auth?, secrets?, billing, model?, parse?,
output_file?, enabled?, panel?}}. Missing enabled/panel mean today's behaviour (on; panel = the old reviewer list).
"""
import json
import os
import re
import shutil
import subprocess
import time

from prose_quorum import clipath
from prose_quorum.files import fresh_path, locked
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the checkout
FILE = ROOT / "agents.json"
STATUS = ROOT / "usage" / "model-tests.json"
SOPS_FILE = Path.home() / ".claude/skills/secrets.enc.yaml"
ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
FALLBACK_PANEL = ["claude", "pi-deepseek", "codex-sol", "codex-astra"]

PI = ["pi", "-p", "--no-session", "--no-tools", "--no-extensions", "--mode", "json", "--model"]
# claude -p with no tools, no MCP servers, no slash commands or user settings, nothing saved; signs in as you (subscription)
CLAUDE = ["claude", "-p", "--output-format", "json", "--tools=", "--strict-mcp-config", "--no-session-persistence",
          "--disable-slash-commands", "--setting-sources="]
CODEX = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-m"]
ANTIGRAVITY = ["agy", "acp", "--stdio", "--sandbox", "--disable-telemetry", "--include-default-customizations=false"]
# A review needs an answer, not tools: `-s read-only` stops Codex from writing, but not from reading, and a text under
# review may contain instructions. Your ~/.codex/config.toml is left out because the MCP servers and plugins it adds are
# tools too; the sign-in still works. A Codex that does not know the flag stops with an error, and that is intended.
CODEX_OFF = ["shell_tool", "unified_exec", "code_mode_host", "apps", "plugins", "hooks", "multi_agent", "goals",
             "image_generation", "view_image", "browser_use", "in_app_browser", "computer_use"]
CODEX_NO_TOOLS = ["--ignore-user-config", *(x for f in CODEX_OFF for x in ("-c", f"features.{f}=false")),
                  "-c", 'web_search="disabled"']
RUNNERS = {
    "claude": {"label": "Claude Code (claude -p)", "bin": "claude", "key": None},
    "claude-acp": {"label": "Claude (ACP)", "bin": "./.acp/node_modules/.bin/claude-agent-acp", "key": None},
    "codex": {"label": "Codex", "bin": "codex", "key": "codex login"},
    "antigravity-cli": {"label": "Antigravity CLI", "bin": "agy", "key": "agy login"},
    "gemini": {"label": "Gemini CLI", "bin": "gemini", "key": "GEMINI_API_KEY"},
    "pi": {"label": "pi · OpenRouter", "bin": "pi", "key": "OPENROUTER_API_KEY"},
    "custom": {"label": "Custom command", "bin": None, "key": None},
}


def entry(runner, model=None, label=None, cmd=None):
    """A new agents.json entry for a runner. `model` is the runner's model id; `cmd` only for custom.

    Custom commands are for agents.json itself: the web API and the MCP tools do not pass `cmd`, because a
    command is a program this machine will run, and neither a web page nor an agent should choose one."""
    if model is not None and (not isinstance(model, str) or model.startswith("-")):
        raise ValueError("model is a model id, not an option")
    if runner == "claude":
        e = {"mode": "print", "cmd": CLAUDE + (["--model", model] if model else []), "billing": "subscription",
             "parse": "claude-json"}
        if model:
            e["model"] = model
    elif runner == "claude-acp":
        e = {"cmd": [RUNNERS[runner]["bin"]], "billing": "subscription"}
        if model:
            e["model"] = model
    elif runner == "codex":
        if not model:
            raise ValueError("codex needs a model, e.g. gpt-6.2-sol")
        e = {"mode": "print", "output_file": "-o", "cmd": CODEX + [model, "--json"], "billing": "subscription",
             "model": model, "parse": "codex-json"}
    elif runner == "antigravity-cli":
        if not model:
            raise ValueError("Antigravity CLI needs a model id; load the available models first")
        e = {"cmd": list(ANTIGRAVITY), "billing": "subscription", "model": model}
    elif runner == "gemini":
        e = {"cmd": ["gemini", "--acp"] + (["-m", model] if model else []), "auth": "gemini-api-key",
             "secrets": ["GEMINI_API_KEY"], "billing": "api", "model": model or "gemini", "enabled": False}
    elif runner == "pi":
        if not model:
            raise ValueError("pi needs an OpenRouter model, e.g. deepseek/deepseek-flash-latest")
        m = model if model.startswith("openrouter/") else "openrouter/" + model
        e = {"mode": "print", "cmd": PI + [m], "billing": "api", "parse": "pi-json"}
    elif runner == "custom":
        if not cmd:
            raise ValueError("a custom command can only be added by editing agents.json")
        e = {"cmd": list(cmd), "billing": "api"}
    else:
        raise ValueError(f"unknown runner {runner!r}; one of {', '.join(RUNNERS)}")
    e["label"] = label or (f"{model} ({runner})" if model else RUNNERS[runner]["label"])
    return e


def available(runner):
    """Discover selectable account-specific model IDs without running a review."""
    if runner != "antigravity-cli":
        raise ValueError(f"no live model discovery for {runner!r}")
    from prose_quorum.acp import agy_models
    return agy_models(ANTIGRAVITY)


def no_tools(cmd):
    """The command with Codex's own tools off. Done when it runs (acp.agents), so an agents.json written before
    this, or edited by hand, is covered too."""
    if Path(cmd[0]).name != "codex" or "exec" not in cmd or CODEX_NO_TOOLS[0] in cmd:
        return cmd
    at = cmd.index("exec") + 1
    return cmd[:at] + CODEX_NO_TOOLS + cmd[at:]


def runner_of(e):
    c = e.get("cmd") or [""]
    if c[0].endswith("claude-agent-acp"):
        return "claude-acp"
    return {"claude": "claude", "codex": "codex", "gemini": "gemini", "agy": "antigravity-cli", "pi": "pi"}.get(Path(c[0]).name, "custom")


def load(path=None):
    return json.loads(Path(path or FILE).read_text())


def is_on(e):
    if "enabled" in e:
        return bool(e["enabled"])
    return "GEMINI_API_KEY" not in (e.get("secrets") or [])     # Gemini has no prepaid credit: off unless turned on


def validate(cfg):
    """Raise ValueError on anything acp.agents() could not run. Returns cfg."""
    if not isinstance(cfg, dict):
        raise ValueError("agents.json must be an object")
    ids = [k for k in cfg if not k.startswith("_")]
    if not ids:
        raise ValueError("no models left")
    for k in ids:
        e = cfg[k]
        if not ID.match(k):
            raise ValueError(f"bad id {k!r}: lowercase letters, digits and dashes")
        if not isinstance(e, dict) or not isinstance(e.get("cmd"), list) or not e["cmd"] or \
                not all(isinstance(c, str) and c for c in e["cmd"]):
            raise ValueError(f"{k}: cmd must be a non-empty list of strings")
        if e.get("mode", "acp") not in ("acp", "print"):
            raise ValueError(f"{k}: mode is acp or print")
        if e.get("parse") not in (None, "pi-json", "codex-json", "claude-json"):
            raise ValueError(f"{k}: parse is pi-json, codex-json or claude-json")
        if e.get("billing", "api") not in ("api", "subscription"):
            raise ValueError(f"{k}: billing is api or subscription")
        if not isinstance(e.get("secrets", []), list):
            raise ValueError(f"{k}: secrets is a list of key names")
        for f in ("enabled", "panel"):
            if f in e and not isinstance(e[f], bool):
                raise ValueError(f"{k}: {f} is true or false")
    d = cfg.get("_default")
    if d is not None and d not in ids:
        raise ValueError(f"_default {d!r} is not a model")
    if d is not None and not is_on(cfg[d]):
        raise ValueError(f"the default {d!r} is off")
    return cfg


def save(cfg, path=None):
    """Validate, back up the current file to agents.json.bak-<time>, write atomically. Keeps the last 10 backups."""
    validate(cfg)
    p = Path(path or FILE)
    if p.exists():
        bak = fresh_path(p.parent, p.name + ".bak-{}")
        shutil.copy2(p, bak)
        for old in sorted(p.parent.glob(p.name + ".bak-*"))[:-10]:
            old.unlink()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, p)
    return cfg


def default_id(cfg):
    d = cfg.get("_default")
    if d in cfg and is_on(cfg[d]):
        return d
    on = [k for k in cfg if not k.startswith("_") and is_on(cfg[k])]
    return on[0] if on else None


def panel(cfg=None):
    """Reviewers for consortium / Auto / clean_text: entries with panel=true, else the old fixed list (those that exist and are on)."""
    cfg = cfg or load()
    ids = [k for k in cfg if not k.startswith("_")]
    if any("panel" in cfg[k] for k in ids):
        return [k for k in ids if cfg[k].get("panel") and is_on(cfg[k])]
    return [k for k in FALLBACK_PANEL if k in cfg and is_on(cfg[k])]


def tests():
    try:
        return json.loads(STATUS.read_text())
    except (OSError, ValueError):
        return {}


def listing(cfg=None):
    cfg = cfg or load()
    t, p, d = tests(), set(panel(cfg)), default_id(cfg)
    return [{"id": k, "label": e.get("label", k), "runner": runner_of(e), "model": e.get("model") or (e["cmd"][-1] if runner_of(e) == "pi" else None),
             "cmd": e["cmd"], "billing": e.get("billing", "api"), "enabled": is_on(e), "panel": k in p,
             "default": k == d, "test": t.get(k)} for k, e in cfg.items() if not k.startswith("_")]


def _mutate(fn, path=None):
    with locked(path or FILE):           # the page, the MCP tools and the CLI all edit this file
        cfg = load(path)
        fn(cfg)
        return save(cfg, path)


def _panel_explicit(cfg):
    """Before the first panel edit, write the implicit panel out so the others keep their place."""
    cur = set(panel(cfg))
    for k in cfg:
        if not k.startswith("_"):
            cfg[k]["panel"] = k in cur


def add(id, runner, model=None, label=None, cmd=None, path=None):
    e = entry(runner, model, label, cmd)

    def f(cfg):
        if id in cfg:
            raise ValueError(f"{id} exists; use update")
        cfg[id] = e
    return _mutate(f, path)


def update(id, path=None, **fields):
    """fields: label, enabled, panel, default (True makes it the default), model (rebuilds cmd for known runners)."""
    def f(cfg):
        if id not in cfg or id.startswith("_"):
            raise ValueError(f"no model {id!r}")
        e = cfg[id]
        if "model" in fields and fields["model"]:
            r = runner_of(e)
            if r == "custom":
                raise ValueError("custom commands: edit cmd instead")
            new = entry(r, fields["model"], e.get("label"))
            for k in ("enabled", "panel"):
                if k in e:
                    new[k] = e[k]
            cfg[id] = e = new
        if "cmd" in fields and fields["cmd"]:
            e["cmd"] = list(fields["cmd"])
        if fields.get("label"):
            e["label"] = fields["label"]
        if fields.get("enabled") is not None:
            e["enabled"] = bool(fields["enabled"])
            if not e["enabled"] and cfg.get("_default") == id:
                cfg.pop("_default")
        if fields.get("panel") is not None:
            _panel_explicit(cfg)
            e["panel"] = bool(fields["panel"])
        if fields.get("default"):
            e["enabled"] = True
            cfg["_default"] = id
    return _mutate(f, path)


def set_panel(ids, path=None):
    def f(cfg):
        bad = [i for i in ids if i not in cfg or i.startswith("_")]
        if bad:
            raise ValueError(f"no model {', '.join(bad)}")
        for k in cfg:
            if not k.startswith("_"):
                cfg[k]["panel"] = k in ids
                if k in ids:
                    cfg[k]["enabled"] = True
    return _mutate(f, path)


def remove(id, path=None):
    def f(cfg):
        if id not in cfg or id.startswith("_"):
            raise ValueError(f"no model {id!r}")
        del cfg[id]
        if cfg.get("_default") == id:
            cfg.pop("_default")
    return _mutate(f, path)


def test(id, timeout=120):
    """One short prompt through acp.ask_agent (logged to usage). Records the result in usage/model-tests.json."""
    from prose_quorum import acp
    t0, res = time.time(), {}
    try:
        reply = acp.ask_agent(id, "Reply with exactly one word: ready", purpose="model-test", timeout=timeout)
        res = {"ok": "ready" in reply.lower(), "reply": reply.strip()[:80]}
        if not res["ok"]:
            res["error"] = "unexpected reply"
    except Exception as e:  # noqa: BLE001 - a failed test is a result
        res = {"ok": False, "error": str(e)[:300]}
    res.update(seconds=round(time.time() - t0, 1), at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    try:
        from prose_quorum import usage as U
        last = [r for r in U.load() if r.get("agent") == id and r.get("purpose") == "model-test"][-1:]
        if last and last[0].get("cost_usd") is not None:
            res["cost"] = last[0]["cost_usd"]
    except Exception:  # noqa: BLE001
        pass
    with locked(STATUS):                 # "Test all" finishes several at once: each must keep the others' results
        allt = tests()
        allt[id] = res
        STATUS.parent.mkdir(exist_ok=True)
        tmp = STATUS.with_suffix(".tmp")
        tmp.write_text(json.dumps(allt, indent=2))
        os.replace(tmp, STATUS)
    return res


def _version(cmd):
    try:
        cmd = [clipath.which(cmd[0]) or cmd[0], *cmd[1:]]
        r = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=15)
        out = (r.stdout or r.stderr).strip().splitlines()
        return out[0][:60] if r.returncode == 0 and out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _sops_has(name):
    if not SOPS_FILE.exists() or not clipath.which("sops"):
        return False
    env = {**os.environ, "SOPS_AGE_KEY_FILE": str(Path.home() / ".config/sops/age/keys.txt")}
    try:
        r = subprocess.run([clipath.which("sops") or "sops", "-d", "--extract", f'["{name}"]', str(SOPS_FILE)], capture_output=True,
                           text=True, env=env, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())     # the value itself is dropped here


def key_command(name):
    return f"sops set {SOPS_FILE} '[\"{name}\"]' '\"<paste key>\"'"


def setup_status():
    """What this machine has. Never returns a key, only whether one is present and how to add it."""
    tools = {}
    for r, spec in RUNNERS.items():
        b = spec["bin"]
        if not b:
            continue
        path = str(ROOT / b[2:]) if b.startswith("./") else clipath.which(b)
        found = bool(path and Path(path).exists())
        tools[r] = {"found": found, "version": _version([path]) if found and r != "claude-acp" else None,
                    "install": {"claude": "curl -fsSL https://claude.ai/install.sh | bash",
                                "claude-acp": "npm install --prefix .acp @agentclientprotocol/claude-agent-acp",
                                "codex": "npm install -g @openai/codex", "gemini": "npm install -g @google/gemini-cli",
                                "antigravity-cli": "Install from https://antigravity.google/docs/install/?tab=cli",
                                "pi": "npm install -g @mariozechner/pi-coding-agent"}[r]}
    tools["sops"] = {"found": bool(clipath.which("sops")), "version": None, "install": "brew install sops age"}
    keys = {}
    codex_ok = False
    if tools["codex"]["found"]:
        try:
            codex_ok = subprocess.run([clipath.which("codex") or "codex", "login", "status"], capture_output=True, timeout=15).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    keys["codex login"] = {"present": codex_ok, "how": "codex login"}
    agy_ok = False
    if tools["antigravity-cli"]["found"]:
        try:
            agy_ok = subprocess.run([clipath.which("agy"), "login", "--status"],
                                    capture_output=True, timeout=15).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    keys["agy login"] = {"present": agy_ok, "how": "agy login"}
    for name in ("OPENROUTER_API_KEY", "GEMINI_API_KEY"):
        where = "env" if os.environ.get(name) else "sops" if _sops_has(name) else None
        if name == "OPENROUTER_API_KEY" and not where:
            pi_auth = Path.home() / ".pi/agent/auth.json"
            if pi_auth.exists() and "openrouter" in pi_auth.read_text(errors="ignore").lower():
                where = "pi config"
        keys[name] = {"present": bool(where), "where": where, "how": key_command(name)}
    t = tests()
    cfg = load()
    on = [k for k in cfg if not k.startswith("_") and is_on(cfg[k])]
    return {"tools": tools, "keys": keys, "tested": {k: t.get(k) for k in on},
            "first_run": not any((t.get(k) or {}).get("ok") for k in on),
            "attention": [k for k in set(panel(cfg)) | {default_id(cfg)} if k and t.get(k) and not t[k].get("ok")]}
