"""Small file helpers shared by the document store, the model list and the logs. Stdlib only."""
import contextlib
import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path

try:
    import fcntl
except ImportError:          # Windows: the lock then covers this process only
    fcntl = None

ROOT = Path(__file__).resolve().parent.parent  # the checkout
LOCKS = ROOT / "usage" / "locks"
_guard = threading.Lock()
_threads = {}


@contextlib.contextmanager
def locked(path):
    """One writer at a time for `path`, across threads and across processes (the server, the MCP server, the CLI).

    Lock files live in usage/locks, not beside the file: a document folder moves to the Trash as a whole, and
    a lock inside it would go with it. Re-entrant within a thread."""
    key = hashlib.sha1(str(Path(path).absolute()).encode()).hexdigest()[:20]
    with _guard:
        slot = _threads.setdefault(key, {"lock": threading.RLock(), "depth": 0, "file": None})
    with slot["lock"]:
        if slot["depth"] == 0 and fcntl:
            LOCKS.mkdir(parents=True, exist_ok=True)
            slot["file"] = open(LOCKS / f"{key}.lock", "a")
            fcntl.flock(slot["file"], fcntl.LOCK_EX)
        slot["depth"] += 1
        try:
            yield
        finally:
            slot["depth"] -= 1
            if slot["depth"] == 0 and slot["file"]:
                slot["file"].close()          # closing releases the lock
                slot["file"] = None


def read_jsonl(path):
    """Every readable record of a JSONL file; [] when it does not exist.

    Lines end at "\\n" only. `str.splitlines()` also breaks on U+2028, U+0085 and form feeds, which JSON
    allows raw inside a string, so one such character in a text made its whole history unreadable.
    A line cut short by a crash is skipped rather than taking every other record with it."""
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_bytes().decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def append_jsonl(path, record):
    """Append one record. Encoded before the file is opened, so text that cannot be encoded writes nothing."""
    data = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as f:
        f.write(data)


def fresh_path(folder, pattern):
    """A path in `folder` that does not exist yet. `pattern` has one {} for the time stamp; sorts by age."""
    folder = Path(folder)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    p, n = folder / pattern.format(stamp), 2
    while p.exists():
        p, n = folder / pattern.format(f"{stamp}-{n}"), n + 1
    return p
