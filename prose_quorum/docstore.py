#!/usr/bin/env python3
"""Document store: texts opened in the editor (paste, CLI, MCP, file). No web code.

data/docs/<id>/source.<lang>.md   the text as created
data/docs/<id>/meta.json          {id, title, lang, created, opened, origin, path}
data/docs/<id>/base.<lang>.md     only when the history no longer leads to the edited text (see page_state)
data/docs/<id>/backups/           copies of the source file taken before every write-back

A store document keeps everything in its own folder (gitignored): history.jsonl, reviews.jsonl,
edited.<lang>.md. Other documents (the mentoring page) keep history/<doc>.jsonl, reviews/<doc>.jsonl and
out/edited/<doc>.<lang>.md. Use history_path / reviews_path / edited_path, never build these by hand.
Current text = the source's frontmatter + the edited file if it exists, else the source.
The viewer shows the source paragraphs with the history replayed on top, so page_state() hands it those two
together; rendering the edited text and replaying the history over it applied every edit twice.
The mentoring document is not in the store and is never listed, saved over, deleted or cleaned.
Deleting moves files to the Trash (or data/docs/.trash where there is none), never removes them.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from prose_quorum.files import append_jsonl, fresh_path, locked, read_jsonl
from prose_quorum.metrics import split_frontmatter, split_paragraphs

root = Path(__file__).resolve().parent.parent  # the checkout
DOCS = root / "data/docs"


class Conflict(ValueError):
    """Someone else changed what this call was about to write: another tab, or another program."""


SAFE = re.compile(r"^[\w-]{1,64}$")
WORD = re.compile(r"\w+", re.UNICODE)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def detect_lang(text):
    """Same rule as prose.py: ru if Cyrillic letters outnumber Latin, else en."""
    ru = len(re.findall(r"[а-яё]", text, re.I))
    en = len(re.findall(r"[a-z]", text, re.I))
    return "ru" if ru > en else "en"


def _slug(title):
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40].strip("-") or "doc"


def _dir(doc_id):
    if not isinstance(doc_id, str) or not SAFE.match(doc_id):
        return None
    return DOCS / doc_id


def _title_of(text):
    for line in split_frontmatter(text)[1].splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:60]
    return "Untitled"


def _write_meta(meta):
    """Replace meta.json atomically, through a temp file in the same folder.

    `write_text` truncates before it writes, so a reader that arrives mid-write gets an empty file,
    `json.loads("")` raises inside the handler thread and the client sees a dropped connection:
    88 of 200 concurrent `GET /d/<id>` failed that way, and a crash mid-write leaves the document
    unreadable and invisible to `list_docs`. Readers now see the old file or the new one.

    The temp name must be unique per writer (`mkstemp`, not a fixed `.json.tmp`): `touch()` runs on
    every page load, so two tabs collide, and a shared temp name had one writer move the other's
    half-written file and the loser then failed on a temp file that no longer existed.
    """
    target = DOCS / meta["id"] / "meta.json"
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".meta-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(meta, ensure_ascii=False, indent=1))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _in_store(doc_id):
    return bool(_dir(doc_id)) and (DOCS / doc_id / "meta.json").exists()


def history_path(doc_id):
    return DOCS / doc_id / "history.jsonl" if _in_store(doc_id) else root / "history" / f"{doc_id}.jsonl"


def reviews_path(doc_id):
    return DOCS / doc_id / "reviews.jsonl" if _in_store(doc_id) else root / "reviews" / f"{doc_id}.jsonl"


def edited_path(doc_id, lang):
    return DOCS / doc_id / f"edited.{lang}.md" if _in_store(doc_id) else root / "out/edited" / f"{doc_id}.{lang}.md"


# ---------- history
def replay(paragraphs, events, lang):
    """The paragraphs after the live events, in order. Mirrors working() in template.html."""
    undone = {e.get("of") for e in events if e.get("type") == "undo"}
    out = list(paragraphs)
    for e in events:
        if e.get("type") == "edit" and e.get("lang") == lang and e.get("n") not in undone:
            out[e["p"]] = e["after"]
    return out


def _same_text(a, b):
    lines = lambda s: re.sub(r"\r\n?", "\n", s).strip()
    return lines(a) == lines(b)


def append_event(doc_id, lang, ev, text=None):
    """Append one history event and, when given, write the text it leads to. Raises Conflict when `ev["n"]`
    does not follow the last event on disk: another tab has edited the document since this one read it."""
    data = None if text is None else text.encode("utf-8")
    hf = history_path(doc_id)
    with locked(hf):
        events = read_jsonl(hf)
        nxt = (events[-1].get("n") or 0) + 1 if events else 1
        if ev.get("n") is None:
            ev["n"] = nxt
        elif ev["n"] != nxt:
            raise Conflict("this document was changed in another tab or program")
        append_jsonl(hf, ev)
        if data is not None:
            ef = edited_path(doc_id, lang)
            ef.parent.mkdir(parents=True, exist_ok=True)
            ef.write_bytes(data)
    return ev


def _source_path(meta):
    d = DOCS / meta["id"]
    base = d / f"base.{meta['lang']}.md"
    return base if base.exists() else d / f"source.{meta['lang']}.md"


def page_state(doc_id):
    """The text the viewer renders: replaying the history over its paragraphs gives the current text.

    That holds for every document edited since 0.1.1. Before it, a page reloaded after a deletion numbered its
    paragraphs from the edited text, so an older history can point at the wrong ones; edited.<lang>.md can also
    be changed by hand. The edited text is what the person last saw and it always wins: it becomes
    base.<lang>.md, and the history that no longer fits it is set aside (kept in the folder), except for the
    dismissed remarks, which do not depend on paragraph numbers.
    """
    meta = get(doc_id)
    if not meta:
        raise KeyError(doc_id)
    lang, hf = meta["lang"], history_path(doc_id)
    with locked(hf):
        base = _source_path(meta).read_text(encoding="utf-8")
        ef = edited_path(doc_id, lang)
        if not ef.exists():
            return base
        edited, events = ef.read_text(encoding="utf-8"), read_jsonl(hf)
        try:
            now = replay(split_paragraphs(split_frontmatter(base)[1]), events, lang)
            if _same_text("\n\n".join(p for p in now if p.strip()), edited):
                return base
        except (KeyError, IndexError, TypeError):
            pass
        undone = {e.get("of") for e in events if e.get("type") == "undo"}
        keep = [e for e in events if e.get("type") == "dismiss" and e.get("n") not in undone]
        (DOCS / doc_id / f"base.{lang}.md").write_text(edited, encoding="utf-8")
        if hf.exists():
            os.replace(hf, fresh_path(hf.parent, "history-{}.jsonl"))
        for n, e in enumerate(keep, 1):
            append_jsonl(hf, {**e, "n": n})
        return edited


# ---------- documents
def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def create(text, title=None, lang=None, path=None, origin="paste"):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty text")
    if title is not None and not isinstance(title, str):
        raise ValueError("title must be text")
    if origin not in ("paste", "cli", "mcp", "file"):
        raise ValueError("bad origin")
    if lang is not None and not re.match(r"^[a-z]{2,3}$", str(lang)):
        raise ValueError("bad lang")
    if not re.search(r"\w+[^\n]*[.!?…]|(?:\w+\W+){5,}", re.sub(r"(?m)^\s*(#+|[-*])\s.*$", "", text)):
        raise ValueError("no sentences to measure: add at least one paragraph of prose")
    if path is not None:   # write-back target: an existing text file only, never a config or binary
        pp = Path(str(path)).expanduser()
        real = pp.resolve() if pp.is_absolute() else pp       # judged by what it is, not by what a link to it is called
        if not pp.is_absolute() or not real.is_file() or real.suffix.lower() not in (".md", ".markdown", ".txt"):
            raise ValueError("path must be an existing absolute .md, .markdown or .txt file")
        path = real
    title = (title or "").strip() or _title_of(text)
    lang = lang or detect_lang(text)
    created = _now()
    doc_id = f"{_slug(title)}-{hashlib.sha1((text + created).encode()).hexdigest()[:6]}"
    meta = {"id": doc_id, "title": title, "lang": lang, "created": created, "opened": created,
            "origin": origin, "path": str(path) if path else None}
    if path:
        meta["disk"] = _digest(path)       # what save() compares, so a file changed since is not overwritten unasked
    d = DOCS / doc_id
    d.mkdir(parents=True, exist_ok=True)
    (d / f"source.{lang}.md").write_text(text, encoding="utf-8")
    _write_meta(meta)
    return meta


def get(doc_id):
    d = _dir(doc_id)
    f = d / "meta.json" if d else None
    return json.loads(f.read_text()) if f and f.exists() else None


def current_text(doc_id):
    meta = get(doc_id)
    if not meta:
        raise KeyError(doc_id)
    source = (DOCS / doc_id / f"source.{meta['lang']}.md").read_text(encoding="utf-8")
    edited = edited_path(doc_id, meta["lang"])
    if edited.exists():                    # the editor works on the paragraphs; the frontmatter is put back here
        return split_frontmatter(source)[0] + edited.read_text(encoding="utf-8")
    return source


def list_docs():
    out = []
    for f in DOCS.glob("*/meta.json") if DOCS.exists() else []:
        if f.parent.name.startswith("."):
            continue
        try:
            meta = json.loads(f.read_text())
            meta["words"] = len(WORD.findall(split_frontmatter(current_text(meta["id"]))[1]))
            out.append(meta)
        except (OSError, ValueError, KeyError):
            continue
    return sorted(out, key=lambda m: m["created"], reverse=True)


def touch(doc_id):
    """Record that the document was opened. Returns its meta, or None."""
    meta = get(doc_id)
    if meta:
        meta["opened"] = _now()
        _write_meta(meta)
    return meta


def _changed_on_disk(meta, target):
    if not target.exists():
        return "is no longer there"
    if "disk" in meta:
        same = _digest(target) == meta["disk"]
    else:                                  # opened before 0.1.1: the stored source is the file as it was
        same = _same_text(target.read_text(encoding="utf-8", errors="replace"),
                          (DOCS / meta["id"] / f"source.{meta['lang']}.md").read_text(encoding="utf-8"))
    return None if same else "has changed on disk since you opened it here"


def save(doc_id, force=False):
    """Write the current text back to meta.path, after copying what is on disk there to backups/.

    Raises Conflict when that file is not the one this document was opened from (or last saved to), unless
    force=True, which the person has to choose after being told."""
    meta = get(doc_id)
    if not meta:
        raise KeyError(doc_id)
    if not meta.get("path"):
        raise ValueError("document has no source file")
    target = Path(meta["path"])
    why = _changed_on_disk(meta, target)
    if why and not force:
        raise Conflict(f"{target.name} {why}")
    text = current_text(doc_id)
    backup = None
    if target.exists():
        bdir = DOCS / doc_id / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        b = fresh_path(bdir, "{}." + meta["lang"] + ".md")
        shutil.copy2(target, b)
        backup = str(b)
        if b"\r\n" in b.read_bytes():
            text = re.sub(r"\r?\n", "\r\n", text)
    target.write_bytes(text.encode("utf-8"))
    meta["disk"] = _digest(target)
    _write_meta(meta)
    return {"path": str(target), "backup": backup}


def _to_trash(paths):
    """The macOS Trash through `trash`, else ~/.Trash, else data/docs/.trash: moved in every case, never removed."""
    if shutil.which("trash"):
        try:
            subprocess.run(["trash", *map(str, paths)], check=True, capture_output=True)
            return
        except (OSError, subprocess.CalledProcessError):
            paths = [p for p in paths if p.exists()]
    home = Path.home() / ".Trash"
    bins = ([home] if sys.platform == "darwin" and home.is_dir() else []) + [DOCS / ".trash"]
    for p in paths:
        for k, b in enumerate(bins):
            try:
                b.mkdir(parents=True, exist_ok=True)
                dest = b / p.name
                shutil.move(str(p), str(dest if not dest.exists() else fresh_path(b, p.stem + " {}" + p.suffix)))
                break
            except OSError:
                if k == len(bins) - 1:
                    raise


def delete(doc_id):
    """Move the document's files to the Trash. Returns the paths moved."""
    if not get(doc_id):
        raise KeyError(doc_id)
    cands = [DOCS / doc_id, root / "history" / f"{doc_id}.jsonl", root / "reviews" / f"{doc_id}.jsonl",
             *sorted((root / "out/edited").glob(f"{doc_id}.*.md"))]
    found = [p for p in cands if p.exists()]
    if found:
        _to_trash(found)
    return [str(p) for p in found]


def stale(days):
    cut = datetime.now(timezone.utc) - timedelta(days=days)
    return [m for m in list_docs() if datetime.fromisoformat(m["opened"]) <= cut]


def cleanup(days, dry_run=True):
    docs = stale(days)
    if dry_run:
        return {"would_delete": [m["id"] for m in docs]}
    for m in docs:
        delete(m["id"])
    return {"deleted": [m["id"] for m in docs]}
