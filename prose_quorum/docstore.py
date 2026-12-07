#!/usr/bin/env python3
"""Document store: texts opened in the editor (paste, CLI, MCP, file). No web code.

data/docs/<id>/source.<lang>.md   the text as created
data/docs/<id>/meta.json          {id, title, lang, created, opened, origin, path}
data/docs/<id>/backups/           copies of the source file taken before every write-back

A store document keeps everything in its own folder (gitignored): history.jsonl, reviews.jsonl,
edited.<lang>.md. Other documents (the mentoring page) keep history/<doc>.jsonl, reviews/<doc>.jsonl and
out/edited/<doc>.<lang>.md. Use history_path / reviews_path / edited_path, never build these by hand.
Current text = the edited file if it exists, else the source.
The mentoring document is not in the store and is never listed, saved over, deleted or cleaned.
Deleting moves files to the macOS Trash (`trash`), never removes them.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

root = Path(__file__).resolve().parent.parent  # the checkout
DOCS = root / "data/docs"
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
    for line in text.splitlines():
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


def create(text, title=None, lang=None, path=None, origin="paste"):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty text")
    if origin not in ("paste", "cli", "mcp", "file"):
        raise ValueError("bad origin")
    if lang is not None and not re.match(r"^[a-z]{2,3}$", str(lang)):
        raise ValueError("bad lang")
    if not re.search(r"\w+[^\n]*[.!?…]|(?:\w+\W+){5,}", re.sub(r"(?m)^\s*(#+|[-*])\s.*$", "", text)):
        raise ValueError("no sentences to measure: add at least one paragraph of prose")
    if path is not None:   # write-back target: an existing text file only, never a config or binary
        pp = Path(path).expanduser()
        if not pp.is_absolute() or not pp.is_file() or pp.suffix.lower() not in (".md", ".markdown", ".txt"):
            raise ValueError("path must be an existing absolute .md, .markdown or .txt file")
        path = pp.resolve()
    title = (title or "").strip() or _title_of(text)
    lang = lang or detect_lang(text)
    created = _now()
    doc_id = f"{_slug(title)}-{hashlib.sha1((text + created).encode()).hexdigest()[:6]}"
    meta = {"id": doc_id, "title": title, "lang": lang, "created": created, "opened": created,
            "origin": origin, "path": str(path) if path else None}
    d = DOCS / doc_id
    d.mkdir(parents=True, exist_ok=True)
    (d / f"source.{lang}.md").write_text(text)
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
    edited = edited_path(doc_id, meta["lang"])
    if edited.exists():
        return edited.read_text()
    return (DOCS / doc_id / f"source.{meta['lang']}.md").read_text()


def list_docs():
    out = []
    for f in DOCS.glob("*/meta.json") if DOCS.exists() else []:
        try:
            meta = json.loads(f.read_text())
            meta["words"] = len(WORD.findall(current_text(meta["id"])))
            out.append(meta)
        except (OSError, ValueError, KeyError):
            continue
    return sorted(out, key=lambda m: m["created"], reverse=True)


def touch(doc_id):
    meta = get(doc_id)
    if meta:
        meta["opened"] = _now()
        _write_meta(meta)
    return meta


def save(doc_id):
    """Write the current text back to meta.path, after copying what is on disk there to backups/."""
    meta = get(doc_id)
    if not meta:
        raise KeyError(doc_id)
    if not meta.get("path"):
        raise ValueError("document has no source file")
    target = Path(meta["path"])
    backup = None
    if target.exists():
        bdir = DOCS / doc_id / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        b = bdir / f"{stamp}.{meta['lang']}.md"
        shutil.copy2(target, b)
        backup = str(b)
    target.write_text(current_text(doc_id))
    return {"path": str(target), "backup": backup}


def delete(doc_id):
    """Move the document's files to the Trash. Returns the paths moved."""
    if not get(doc_id):
        raise KeyError(doc_id)
    cands = [DOCS / doc_id, root / "history" / f"{doc_id}.jsonl", root / "reviews" / f"{doc_id}.jsonl",
             *sorted((root / "out/edited").glob(f"{doc_id}.*.md"))]
    found = [p for p in cands if p.exists()]
    if found:
        subprocess.run(["trash", *map(str, found)], check=True)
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
