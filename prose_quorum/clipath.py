"""Find the agent CLIs (claude, codex, pi, gemini) when the server was not started from your shell.

The Mac app, launchd, an IDE or an MCP client start serve.py with a bare PATH such as
/usr/bin:/bin, so `claude`, `codex` and `pi` in ~/.local/bin, /opt/homebrew/bin or an npm/nvm
folder are not found. `ensure_path()` adds your login shell's PATH and the usual install folders
to this process once; `which()` and `missing()` use it.
"""
import glob
import os
import shutil
import subprocess
import sys
import threading

KNOWN_DIRS = ["~/.local/bin", "~/.claude/local", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin",
              "~/.npm/bin", "~/.bun/bin", "~/.volta/bin", "~/.cargo/bin", "~/Library/pnpm", "~/.local/share/pnpm",
              "~/.deno/bin", "/opt/local/bin"]
GLOB_DIRS = ["~/.nvm/versions/node/*/bin", "~/.fnm/node-versions/*/installation/bin",
             "~/.local/share/fnm/node-versions/*/installation/bin", "~/.asdf/installs/nodejs/*/bin"]
_MARK = "__PROSE_QUORUM_PATH__"
_lock = threading.Lock()
_done = False
_added = []


def shell_path(timeout=6):
    """PATH as your interactive login shell sets it (zsh/bash rc files included); "" if that fails."""
    shell = os.environ.get("SHELL") or ("/bin/zsh" if sys.platform == "darwin" else "/bin/bash")
    for flags in ("-ilc", "-lc"):
        try:
            r = subprocess.run([shell, flags, f'printf "{_MARK}%s{_MARK}" "$PATH"'], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            continue
        parts = (r.stdout or "").split(_MARK)
        if len(parts) >= 3 and parts[1].strip():
            return parts[1].strip()
    return ""


def candidate_dirs(include_shell=True):
    dirs = shell_path().split(os.pathsep) if include_shell and not os.environ.get("PROSE_QUORUM_NO_SHELL_PATH") else []
    dirs += [os.path.expanduser(d) for d in KNOWN_DIRS]
    for g in GLOB_DIRS:   # newest node version first
        dirs += sorted(glob.glob(os.path.expanduser(g)), reverse=True)
    return dirs


def ensure_path():
    """Add the missing folders to os.environ["PATH"], once per process. Returns the folders added."""
    global _done
    with _lock:
        if _done:
            return list(_added)
        have = os.environ.get("PATH", "").split(os.pathsep)
        for d in candidate_dirs():
            if d and d not in have and d not in _added and os.path.isdir(d):
                _added.append(d)
        if _added:
            os.environ["PATH"] = os.pathsep.join([p for p in have if p] + _added)
        _done = True
        return list(_added)


def which(name):
    """Full path of a CLI, looking past a bare PATH; None when it is not installed anywhere we know."""
    if os.sep in name:
        return name if os.access(name, os.X_OK) else None
    ensure_path()
    return shutil.which(name)


def missing(name):
    """The sentence a failed review shows when a CLI cannot be found."""
    return (f"`{name}` not found: it is not on this server's PATH, your login shell's PATH, or the usual install "
            f"folders (~/.local/bin, /opt/homebrew/bin, npm/nvm). Install it (`python3 prose.py setup` lists how), "
            f"or put its full path in agents.json (`which {name}` in your terminal prints it).")
