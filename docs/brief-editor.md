# Brief: open any text in the editor (paste, CLI/MCP, save, download)

> Written before the code moved into packages: the modules named here now live in `prose_quorum/`, the pages in `web/`, and `annotations.json` in `data/`.

Written 2026-11-25 at the end of the experiments session, for a fresh session to build.

## What the user asked for

1. Paste a new document into the editor and edit it right away.
2. External agents (CLI and MCP) can open the editor on any text.
3. A download option, and the ability to save the file.

## How it works today (the constraint to design around)

- The viewer is **one document baked at build time**. `build.py [file.lang.md ...]` analyses the files
  (metrics, annotations from `annotations.json`, the "after" versions) and injects them into
  `template.html` as `DATA` (`<script id="data">`, replaced at `/*__DATA__*/null`), writing
  `out/mentoring-lens.html`. `serve.py` serves that file at `/example`; `/` is the start page (`web/home.html`).
- The document's identity is `DATA.doc` (`const DOC` in template.html, around line 1446). History,
  reviews and edits are keyed by it: `history/<doc>.jsonl`, and `out/edited/<doc>.<lang>.md` holds the
  current text (serve.py writes it on every history event).
- Everything the modes call already takes text, not a file: `/api/metrics`, `/api/review`,
  `/api/consortium`, `/api/shape`, `/api/diagnose` and `/api/structure-suggest` are POSTed
  `{doc, lang, paragraphs|text}`. So most modes should work on a new document unchanged. The baked parts
  are the initial metrics, the paragraph split, and the hand-written annotations, which a new
  document simply won't have.
- `prose.py` (CLI) already accepts a file, `-` or `--text` for every command, but has no way to open
  the viewer. There is no MCP server in the repo.
- serve.py binds 127.0.0.1:8765 and has no auth. Keep it local-only.

## Proposed design (challenge it if something better shows up)

**Documents as server state, not build output.**
- `docs/` store (or `data/docs/<id>/`): `source.md`, `meta.json` (title, lang, created, origin:
  paste|cli|mcp|file path). The id is a short slug plus hash.
- `POST /api/doc {text, title?, lang?, path?}` creates a document and returns `{id, url}`.
  `GET /api/doc?id=` returns what `build.py` computes today (metrics, paragraphs, after), done live by
  factoring `build.py`'s analysis into a function that both share.
- The viewer loads `/?doc=<id>`: if the id is present, fetch the data instead of the baked `DATA`.
  The baked mentoring page keeps working as before (it's the default document).

**Paste.** A "New document" action: a textarea (or paste anywhere on the empty state) with language
detection (prose.py already has it), then `POST /api/doc` and a navigation to `?doc=<id>`. Paste must
keep paragraph breaks, `## ` headings and `- ` lists (`blocksHTML` already renders those).

**CLI.** `prose.py open FILE|-|--text "…" [--title] [--no-browser]`: starts serve.py if it isn't
running, creates the document, prints the URL and opens it. When a path was given, Save can write back
to that file.

**MCP.** A small stdio MCP server (`mcp_server.py`) with tools: `open_text(text, title?)` → url,
`open_file(path)` → url, `get_text(id)` → current edited text, and `list_docs()`. It calls the same HTTP
API, so the browser and agents see one store. Register it in `.mcp.json` for this repo.

**Save and download.**
- Download: the current edited text as `.md` (one per language, or a zip if several), built client-side
  from `working().texts`. No server needed, so it also works in the static file.
- Save: `POST /api/doc/save {id, lang}` writes the current text to `out/edited/…` (already happens) and,
  when the document came from a file, back to that file, but only after an explicit confirmation that
  names the path. Never overwrite silently. Keep the previous version (history already has it).

## Decisions (user, 2026-11-27)

1. **Save writes back to the original file, with a backup first.** Before every write-back the file as it is on
   disk is copied to `data/docs/<id>/backups/<YYYYMMDD-HHMMSS>.<lang>.md`. Documents without a source file
   (pasted, MCP text) have no write-back: Download only. The UI confirmation names the path.
2. **MCP: local stdio server on MCP "2.0"**, i.e. protocol revision 2026-07-28 via the official Python SDK v2
   (`mcp>=2,<3`). The system Python has mcp 1.26, so the server runs as `uv run --with "mcp>=2,<3" python -m prose_quorum.mcp_server`.
3. **Pasted documents are kept, with a cleanup feature**: delete one document, and a cleanup that lists
   documents not opened for N days (dry run first, then delete). Deleting moves files to the macOS Trash (`trash`), never `rm`.

## Contract (all three slices build against this)

**Store** `docstore.py` (no web code). A document lives in `data/docs/<id>/`:
`source.<lang>.md` (text as created) and `meta.json`:
`{id, title, lang, created, opened, origin: "paste"|"cli"|"mcp"|"file", path: <abs path or null>}`.
`id` = slug of the title (ascii, max 40) + "-" + 6 hex of sha1(text+created); matches `^[\w-]{1,64}$`.
History, reviews and edits keep the existing per-doc paths: `history/<id>.jsonl`, `reviews/<id>.jsonl`,
`out/edited/<id>.<lang>.md`. Current text = `out/edited/<id>.<lang>.md` if it exists, else the source.
Functions: `create(text, title=None, lang=None, path=None, origin="paste") -> meta`, `get(id) -> meta|None`,
`list_docs() -> [meta + {"words": n}] newest first`, `current_text(id) -> str`, `touch(id)` (sets opened),
`save(id) -> {"path", "backup"}` (raises if no path), `delete(id) -> [trashed paths]`,
`stale(days) -> [meta]`, `cleanup(days, dry_run=True) -> {"would_delete"|"deleted": [ids]}`.
Language: `ru` if Cyrillic letters outnumber Latin, else `en` (same rule as prose.py). The mentoring
document is not in the store and is never listed, saved over, deleted or cleaned.

**Build** `build.py` gains `payload(files, doc_id, with_annotations=True) -> dict` and `render(payload) -> html`.
Run as a script it behaves exactly as today. A store document gets the annotation categories but no items.
The payload adds `meta` (the store meta, or null for mentoring).

**HTTP** (serve.py, 127.0.0.1 only):
- `GET /d/<id>` → the viewer rendered live for that document (`touch` on open). 404 page if unknown.
- `POST /api/doc {text, title?, lang?, path?, origin?}` → `{id, url: "/d/<id>", meta}`
- `GET /api/docs` → `[meta+words]`; `GET /api/doc?id=` → `{meta, text}` (current text)
- `POST /api/doc/save {id, path}` → `path` must equal `meta.path` (the client's explicit confirmation);
  → `{path, backup}`; 409 if no source path, 400 on mismatch.
- `POST /api/doc/delete {id}` → `{trashed: [...]}`
- `POST /api/docs/cleanup {days, dry_run}` → `{would_delete|deleted: [meta...]}`

**CLI** `prose.py open FILE|-|--text "…" [--title] [--no-browser]` → starts serve.py if :8765 is not
answering, POSTs `/api/doc` (origin "file" with an absolute path for FILE, "cli" otherwise), prints the URL, opens it.
`prose.py docs [--cleanup DAYS [--yes]]` lists documents / runs cleanup (dry run without --yes).

**MCP** `mcp_server.py` (stdio, SDK v2): tools `open_text(text, title?)`, `open_file(path)`, `get_text(id)`,
`list_docs()`, `save_doc(id)` (write-back with backup; only file-origin docs), `cleanup_docs(days, dry_run=true)`.
Each calls the HTTP API (starting serve.py if needed), so browser and agents share one store. Registered in `.mcp.json`.

## Checks to count it done

- Paste a 3-paragraph text with a heading and a list: the paragraphs, heading and list survive; Measure,
  Review (one agent), Structure and Auto run on it; reload keeps it; the URL is shareable locally.
- `prose.py open data/mentoring.en.md` and `echo "…" | prose.py open -` both open a working editor.
- From another Claude session, the MCP `open_text` tool returns a URL that opens the text, and
  `get_text` returns the edits made in the browser.
- Download gives the edited text with paragraph breaks intact; Save to a source file asks first and
  writes exactly the edited text.
- The baked mentoring page and `/experiments` still work unchanged.
- Light/dark, keyboard focus, and empty states follow `~/.claude/refs/layout-design-rules.md`.

## Repo rules that apply

Branch before committing, stage explicit paths only, `trash` not `rm`, no foreground `sleep`.
Model calls are logged to `usage/usage.jsonl` (gitignored). Gemini has no credit: leave it unticked.
