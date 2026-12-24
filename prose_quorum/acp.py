#!/usr/bin/env python3
"""Minimal Agent Client Protocol (ACP) client: one prompt, one answer.

The app never holds an API key. It starts *your* agent (Claude Code through
its ACP adapter, `cmd acp`, codex-acp, ...) over stdio, and the agent signs
in the way it already does on this machine.

    from prose_quorum.acp import ask
    text = ask(["cmd", "acp"], "Say hi", on_chunk=print)

Review only needs text back, so every tool permission the agent asks for is
refused and file reads/writes are not offered.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import contextlib
import contextvars
import json
import os
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

VERSION = "0.1.2"


class ACPError(RuntimeError):
    pass


class Cancelled(ACPError):
    pass


# ---------- jobs: what a person can stop. The server opens one per request that names it (see serve.py);
# every agent process started inside it, on any thread, is registered, and cancel() kills them all.
class _Job:
    def __init__(self):
        self.procs, self.cancelled, self.lock = set(), False, threading.Lock()


_JOBS = {}
_job = contextvars.ContextVar("job", default=None)


@contextlib.contextmanager
def job(job_id):
    """Run a block as the cancellable job `job_id` (None: not cancellable)."""
    if not job_id:
        yield
        return
    j = _JOBS[job_id] = _Job()
    token = _job.set(j)
    try:
        yield
    finally:
        _job.reset(token)
        if _JOBS.get(job_id) is j:
            del _JOBS[job_id]


def cancel(job_id):
    """Stop a running job. False when there is no such job (it has just finished)."""
    j = _JOBS.get(job_id)
    if not j:
        return False
    with j.lock:
        j.cancelled = True
        procs = list(j.procs)
    for p in procs:
        _kill(p)
    return True


def check_job():
    j = _job.get()
    if j and j.cancelled:
        raise Cancelled("cancelled")


def carry_job(fn):
    """`fn` for a thread pool: worker threads do not inherit the caller's job by themselves."""
    j = _job.get()

    def run(*a, **k):
        token = _job.set(j)
        try:
            return fn(*a, **k)
        finally:
            _job.reset(token)
    return run


def _kill(proc):
    """Kill an agent and what it started: these CLIs are often a launcher around the real process."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (OSError, ProcessLookupError):
        pass


@contextlib.contextmanager
def _started(cmd, **kw):
    """Popen in its own process group, registered with the current job, always gone afterwards."""
    check_job()
    proc = subprocess.Popen(cmd, start_new_session=True, text=True, encoding="utf-8", **kw)
    j = _job.get()
    if j:
        with j.lock:
            j.procs.add(proc)
            late = j.cancelled
        if late:
            _kill(proc)
    try:
        yield proc
    finally:
        _kill(proc)
        proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe and pipe.close()
            except OSError:
                pass
        if j:
            with j.lock:
                j.procs.discard(proc)


def resolve(cmd):
    """cmd with its program as a full path, found even when this process has a bare PATH (see clipath)."""
    from prose_quorum import clipath
    path = clipath.which(cmd[0])
    if not path:
        raise ACPError(clipath.missing(os.path.basename(cmd[0])))
    return [path, *cmd[1:]]


ANTIGRAVITY_AUTH_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")


def _agy_option(session, category):
    options = session.get("configOptions") or []
    return (next((o for o in options if o.get("category") == category), None)
            or next((o for o in options if o.get("id") == category), None) or {})


def _agy_option_values(option):
    def flatten(rows):
        for row in rows:
            if "value" in row:
                yield row
            else:
                yield from flatten(row.get("options") or [])
    return {o["value"]: o.get("name", o["value"]) for o in flatten(option.get("options") or []) if o.get("value")}


def _agy_model_options(session):
    base = _agy_option_values(_agy_option(session, "model"))
    variants = {o["modelId"]: o.get("name", o["modelId"])
                for o in (session.get("models") or {}).get("availableModels", []) if o.get("modelId")}
    return base, variants


def _agy_model_target(session, model):
    base, variants = _agy_model_options(session)
    if model in base:
        return model, None
    if model in variants:
        model_id, _, effort = model.rpartition("-")
        if model_id in base and effort:
            # Efforts depend on the target model; verify against its options once selected.
            return model_id, effort
    raise ACPError(f"Antigravity model {model!r} is not available in this signed-in account; "
                   "refresh the model list in /models or use `prose.py models available antigravity-cli`.")


def agy_models(cmd, timeout=30):
    """Read the account's live ACP model IDs without sending a generation request."""
    with tempfile.TemporaryDirectory(prefix="lens-agy-catalog-") as cwd:
        session = ask(cmd, None, cwd=cwd, timeout=timeout, drop_env=ANTIGRAVITY_AUTH_ENV)
    base, variants = _agy_model_options(session)
    if not base:
        raise ACPError("Antigravity did not return a model list; check `agy login` and your CLI version.")
    supported = {}
    for model in variants:
        try:
            _agy_model_target(session, model)
        except ACPError:
            continue
        supported[model] = variants[model]
    return [{"id": id, "label": label} for id, label in {**base, **supported}.items()]


def ask(cmd, prompt, cwd=None, timeout=300, on_chunk=None, log=None, env=None, auth=None, usage=None, session_mode=None, session_model=None, drop_env=()):
    """Send one prompt in a fresh session, or return session metadata when prompt is None.
    If `usage` is a dict it is filled with what the agent reports: tokens, cost, model."""
    usage = usage if usage is not None else {}
    cmd = resolve(cmd)
    child_env = {**os.environ, **(env or {})}
    for key in drop_env:
        child_env.pop(key, None)
    with contextlib.ExitStack() as stack:
        if not cwd:                                            # empty dir: no repo context
            cwd = stack.enter_context(tempfile.TemporaryDirectory(prefix="lens-acp-", ignore_cleanup_errors=True))
        err = stack.enter_context(open(log, "a")) if log else subprocess.DEVNULL
        proc = stack.enter_context(_started(cmd, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=err, bufsize=1, env=child_env))
        try:
            return _converse(proc, prompt, str(cwd), timeout, on_chunk, auth, usage, session_mode, session_model)
        except (OSError, ValueError) as e:                     # the agent died while being written to
            check_job()
            raise ACPError(f"{os.path.basename(cmd[0])} stopped answering: {e}") from None
        except ACPError:
            check_job()
            raise


def _converse(proc, prompt, cwd, timeout, on_chunk, auth, usage, session_mode=None, session_model=None):
    timer = threading.Timer(timeout, _kill, [proc])
    timer.start()
    next_id, reply = [0], []

    def send(msg):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        proc.stdin.flush()

    def call(method, params):
        next_id[0] += 1
        rid = next_id[0]
        send({"id": rid, "method": method, "params": params})
        for raw in proc.stdout:  # serve notifications and agent requests until our answer arrives
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue  # stray log line on stdout
            if msg.get("id") == rid and "method" not in msg:
                if "error" in msg:
                    e = msg["error"]
                    raise ACPError(f'{method}: {e.get("message")} {json.dumps(e.get("data", ""))[:300]}')
                return msg.get("result") or {}
            if msg.get("method") == "session/update":
                u = msg["params"].get("update", {})
                if u.get("sessionUpdate") == "usage_update":
                    if u.get("cost"):
                        usage["cost"] = u["cost"].get("amount")
                    m = (u.get("_meta") or {}).get("_claude/model")
                    if m:
                        usage["model"] = m
                if u.get("sessionUpdate") == "agent_message_chunk":
                    c = u.get("content") or {}
                    t = c.get("text", "") if c.get("type") == "text" else ""
                    reply.append(t)
                    on_chunk and t and on_chunk(t)
            elif "method" in msg and "id" in msg:  # a request from the agent
                if msg["method"] == "session/request_permission":
                    opts = msg["params"].get("options", [])
                    rej = next((o for o in opts if str(o.get("kind", "")).startswith("reject")), None)
                    send({"id": msg["id"], "result": {"outcome": {"outcome": "selected", "optionId": rej["optionId"]}
                                                      if rej else {"outcome": "cancelled"}}})
                else:
                    send({"id": msg["id"], "error": {"code": -32601, "message": "not offered by the lens"}})
        raise ACPError(f"agent exited during {method} (code {proc.poll()}; timeout {timeout}s?)")

    try:
        init = call("initialize", {"protocolVersion": 1,
                                   "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                                   "clientInfo": {"name": "prose-quorum", "version": VERSION}})
        if auth:  # e.g. Gemini CLI: say which of its sign-in methods to use
            call("authenticate", {"methodId": auth})
        try:
            sess = call("session/new", {"cwd": cwd, "mcpServers": []})
        except ACPError as e:
            methods = ", ".join(m.get("name") or m.get("id", "") for m in init.get("authMethods", []))
            raise ACPError(f"{e}. The agent may need you to sign in first ({methods or 'see its docs'}).") from None
        if prompt is None:  # capability discovery only; never send session/prompt
            return sess
        sid = sess["sessionId"]
        if session_mode:
            call("session/set_mode", {"sessionId": sid, "modeId": session_mode})
        if session_model:
            model, effort = _agy_model_target(sess, session_model)
            def set_option(state, category, value):
                option = _agy_option(state, category)
                if not option.get("id") or value not in _agy_option_values(option):
                    raise ACPError(f"Antigravity did not offer {category} {value!r} for {session_model!r}")
                return call("session/set_config_option", {"sessionId": sid, "configId": option["id"], "value": value})
            config = set_option(sess, "model", model)
            if effort:
                config = set_option(config, "thought_level", effort)
            if (_agy_option(config, "model").get("currentValue") != model or
                    (effort and _agy_option(config, "thought_level").get("currentValue") != effort)):
                raise ACPError(f"agent did not confirm model {session_model!r}")
        result = call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]})
        u = result.get("usage") or {}
        if u:
            usage["tokens"] = {"input": (u.get("inputTokens") or 0) + (u.get("cachedReadTokens") or 0),
                               "cached": u.get("cachedReadTokens") or 0, "cache_write": u.get("cachedWriteTokens") or 0,
                               "output": u.get("outputTokens") or 0}
        mu = ((result.get("_meta") or {}).get("quota") or {}).get("model_usage") or []
        if mu and mu[0].get("model"):
            usage.setdefault("model", mu[0]["model"])
        if result.get("stopReason") not in (None, "end_turn"):
            raise ACPError(f'agent stopped: {result.get("stopReason")}')
        return "".join(reply)
    finally:
        timer.cancel()


AGENTS_FILE = Path(__file__).resolve().parent.parent / "agents.json"


SOPS_FILE = Path.home() / ".claude/skills/secrets.enc.yaml"


def secret(name):
    """Read one key from the SOPS store for the agent's environment. Never printed or saved."""
    env = {**os.environ, "SOPS_AGE_KEY_FILE": str(Path.home() / ".config/sops/age/keys.txt")}
    from prose_quorum import clipath
    r = subprocess.run([clipath.which("sops") or "sops", "-d", "--extract", f'["{name}"]', str(SOPS_FILE)],
                       capture_output=True, text=True, env=env)
    if r.returncode or not r.stdout.strip():
        raise ACPError(f"{name} not found in {SOPS_FILE.name}")
    return r.stdout.strip()


def agents():
    """Configured agents: {id: {label, cmd, auth?, secrets?, mode?, output_file?, enabled, panel, default}}.
    Every entry, on or off (an explicit --agents still runs an off model); the dropdown shows only enabled ones.
    Relative paths in cmd resolve from here. Editing goes through models.py.

    "secrets": ["GEMINI_API_KEY"] puts those SOPS keys into that agent's environment only.
    "auth": "<methodId>" sends ACP authenticate with that method before the session starts.
    "mode": "print" is for CLIs run one prompt at a time (claude -p, pi -p, codex exec): the prompt goes in on stdin and the
    answer is read from stdout, or from a file when "output_file" names the flag that writes it
    (codex exec -o FILE). Run in an empty temp dir; tools stay off through the agent's own flags.
    """
    from prose_quorum import models
    root = AGENTS_FILE.parent
    cfg = json.loads(AGENTS_FILE.read_text())
    panel, default = set(models.panel(cfg)), models.default_id(cfg)
    out = {}
    for k, v in cfg.items():
        if k.startswith("_"):   # "_default" and other file-level settings
            continue
        cmd = models.no_tools([str(root / c) if c.startswith("./") else c for c in v["cmd"]])
        out[k] = {"label": v.get("label", k), "cmd": cmd, "auth": v.get("auth"), "secrets": v.get("secrets", []),
                  "mode": v.get("mode", "acp"), "output_file": v.get("output_file"), "parse": v.get("parse"),
                  "model": v.get("model"), "billing": v.get("billing", "api"),
                  "enabled": models.is_on(v), "panel": k in panel, "default": k == default}
    return out


def _parse_pi(stdout, usage):
    """pi --mode json: JSONL events; the last assistant message carries text, usage and OpenRouter's cost."""
    text = ""
    for l in stdout.splitlines():
        try:
            e = json.loads(l)
        except json.JSONDecodeError:
            continue
        m = e.get("message") or {}
        if e.get("type") == "message_end" and m.get("role") == "assistant":
            text = "".join(c.get("text", "") for c in m.get("content", []) if c.get("type") == "text")
            u = m.get("usage") or {}
            usage["tokens"] = {"input": (u.get("input") or 0) + (u.get("cacheRead") or 0), "cached": u.get("cacheRead") or 0,
                               "cache_write": u.get("cacheWrite") or 0, "output": u.get("output") or 0, "reasoning": u.get("reasoning") or 0}
            if (u.get("cost") or {}).get("total") is not None:
                usage["cost"] = u["cost"]["total"]
            usage["model"] = m.get("model") or usage.get("model")
    return text


CODEX_ANSWER = {"agent_message", "reasoning", "error", "todo_list"}


def _parse_codex(stdout, usage):
    """codex exec --json: the turn.completed event carries token usage (no price). An answer that came with a tool call
    is refused: Codex runs with its tools off (models.CODEX_NO_TOOLS), so a call means one was missed."""
    used = set()
    for l in stdout.splitlines():
        try:
            e = json.loads(l)
        except json.JSONDecodeError:
            continue
        item = e.get("item")
        if isinstance(item, dict) and item.get("type") not in CODEX_ANSWER:
            used.add(str(item.get("tool") or item.get("type")))
        if e.get("type") == "turn.completed":
            u = e.get("usage") or {}
            usage["tokens"] = {"input": u.get("input_tokens") or 0, "cached": u.get("cached_input_tokens") or 0,
                               "cache_write": u.get("cache_write_input_tokens") or 0, "output": u.get("output_tokens") or 0,
                               "reasoning": u.get("reasoning_output_tokens") or 0}
    if used:
        raise ACPError(f"Codex used a tool during a review ({', '.join(sorted(used))[:120]}); its answer was not used")


def _parse_claude(stdout, usage):
    """claude -p --output-format json: one result object with the answer, token usage and the list-price cost."""
    try:
        e = json.loads(stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return ""
    if e.get("is_error"):
        return ""
    u = e.get("usage") or {}
    usage["tokens"] = {"input": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0),
                       "cached": u.get("cache_read_input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0,
                       "output": u.get("output_tokens") or 0,
                       "reasoning": (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0}
    if e.get("total_cost_usd") is not None:
        usage["cost"] = e["total_cost_usd"]
    usage["model"] = next(iter(e.get("modelUsage") or {}), None) or usage.get("model")
    return e.get("result") or ""


PARSERS = {"pi-json": _parse_pi, "codex-json": _parse_codex, "claude-json": _parse_claude}


def ask_print(cmd, prompt, timeout=300, on_chunk=None, log=None, env=None, output_file=None, usage=None, parse=None):
    """One prompt through a non-ACP CLI: stdin in, final answer out (from a file, a JSON event stream, or stdout)."""
    usage = usage if usage is not None else {}
    cmd = resolve(cmd)
    with tempfile.TemporaryDirectory(prefix="lens-print-") as d:
        out_path = Path(d) / "answer.txt"
        full = cmd + ([output_file, str(out_path)] if output_file else []) + (["-"] if output_file else [])
        with contextlib.ExitStack() as stack:
            err = stack.enter_context(open(log, "a")) if log else subprocess.DEVNULL
            proc = stack.enter_context(_started(full, cwd=d, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                                env={**os.environ, **(env or {})}))
            try:
                stdout = proc.communicate(prompt, timeout=timeout)[0] or ""
            except subprocess.TimeoutExpired:
                raise ACPError(f"{cmd[0]}: no answer within {timeout}s") from None
            code = proc.returncode
        check_job()
        parsed = PARSERS[parse](stdout, usage) if parse else None
        text = out_path.read_text() if output_file and out_path.exists() else parsed if parse else stdout
        if code == 2 and os.path.basename(cmd[0]) == "codex":      # it did not accept the options
            raise ACPError("this Codex is too old to run without its tools; update it: npm install -g @openai/codex@latest")
        if code != 0 or not text.strip():
            raise ACPError(f"{cmd[0]} exited {code}: {stdout.strip()[-300:]}")
        if on_chunk:
            on_chunk(text)
        return text


def ask_agent(agent_id, prompt, purpose="other", **kw):
    """Ask one configured agent. Every call is logged to usage/usage.jsonl (tokens, cost, its source)."""
    import time
    from prose_quorum import usage as U
    a = agents()[agent_id]
    env = {name: secret(name) for name in a["secrets"]}
    got, t0, text, error = {}, time.time(), "", None
    try:
        if a["mode"] == "print":
            kw.pop("cwd", None)
            text = ask_print(a["cmd"], prompt, env=env, output_file=a["output_file"], usage=got, parse=a["parse"], **kw)
        elif Path(a["cmd"][0]).name == "agy" and a["cmd"][1:2] == ["acp"]:
            if not a.get("model"):
                raise ACPError("Antigravity CLI needs an explicit model id")
            # Review text in a fresh workspace, using the existing Antigravity login, not pay-as-you-go env credentials.
            kw.pop("cwd", None)
            with tempfile.TemporaryDirectory(prefix="lens-agy-") as cwd:
                text = ask(a["cmd"], prompt, cwd=cwd, usage=got, session_mode="plan", session_model=a["model"],
                           drop_env=ANTIGRAVITY_AUTH_ENV, **kw)
        else:
            text = ask(a["cmd"], prompt, env=env, auth=a["auth"], usage=got, **kw)
        return text
    except Exception as e:
        error = e
        raise
    finally:
        try:
            U.record(agent_id, got.get("model") or a["model"], purpose, time.time() - t0, a["billing"],
                     tokens=got.get("tokens"), cost=got.get("cost"), ok=error is None, error=error,
                     prompt_chars=len(prompt), answer_chars=len(text or ""))
        except Exception:  # noqa: BLE001 - logging must never break a review
            pass


if __name__ == "__main__":
    import sys
    print(ask_agent(sys.argv[1] if len(sys.argv) > 1 else "claude", "Reply with exactly: ready", timeout=120))
