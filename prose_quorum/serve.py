#!/usr/bin/env python3
"""Local server for the lens: the viewer plus an append-only edit history on disk.

python3 -m prose_quorum.serve [port]   ->  http://127.0.0.1:8765/

GET  /api/agents                  -> {agents, templates}   (enabled entries of agents.json, templates/*.md)
GET  /models                      -> the Models page (models.html): edit agents.json, first-run setup (?setup=1)
GET  /api/models                  -> [{id, label, runner, model, enabled, panel, default, test}]   (models.listing)
GET  /api/setup                   -> CLIs found, key presence (never values), last tests, first_run
POST /api/models {op: add|update|remove|panel, ...} -> the new listing; validated, agents.json backed up
POST /api/models/available {runner} -> account model IDs and labels (no generation)
POST /api/models/test {id}        -> {ok, seconds, cost?, error?}   one short prompt, logged to usage
GET  /api/reviews?doc=mentoring   -> [run, ...]            from reviews/mentoring.jsonl
POST /api/review {doc, lang, agent, template, paragraphs}
     runs the template through your agent over ACP (blocks until it answers)
GET  /api/history?doc=mentoring   -> [event, ...]  from history/mentoring.jsonl
POST /api/consortium {doc, lang, agents:[...], template, paragraphs, lens?}
     the same template through every agent in parallel -> {consortium, runs:[run...], errors:[{agent, error}]}
POST /api/shape {text, label?} -> structural rarity of that text against data/pool (shape.py)
GET  /experiments                -> the experiment comparison page (experiments.html)
GET  /api/experiments            -> [{name, texts, arms, cells}]
GET  /api/experiment?name=N[&text=T] -> summary (arms x outcomes) or one text with every arm's output
POST /api/judgment {name, text, a, b, winner} -> appends a blind pairwise pick to experiments/N/judgments.jsonl
POST /api/diagnose {text} -> AI-typical structural choices of that text vs data/pool
POST /api/structure-suggest {paragraphs, flag} -> one drafted structural edit for one flagged choice
POST /api/metrics {doc, lang, text} -> metrics.analyse() of that text (live metrics while editing)
POST /api/lint {text, lang} -> humanizer-ru's deterministic gate (humanizer/lint.py); ru only
POST /api/detect {text, lang} -> the same gate plus an over-correction hint (same shape, one extra key)
     text is the document, or the editor's paragraph list; the list keeps paragraph
     indices aligned with the page, and is the shape both routes want
GET  /                           -> the start page (home.html): paste a text, recent documents, the example
GET  /example                    -> the mentoring page, annotated by hand, as an example
GET  /shape.json                 -> where the pool pages fall on structural rarity (out/shape.json, else computed)
POST /api/cancel {job}           -> stops the models a request started with the same "job" is waiting for
GET  /d/<id>                     -> the viewer rendered live for a stored document (404 page if unknown)
POST /api/doc {text, title?, lang?, path?, origin?} -> {id, url, meta}   (docstore.create)
GET  /api/docs                   -> [meta + words]
GET  /api/doc?id=                -> {meta, text}                          (current text, frontmatter included)
POST /api/doc/save {id, path, force?} -> {path, backup}; path must equal meta.path; 409 no source file, 400 mismatch
     409 {error, changed: true} when the file changed on disk since it was opened, unless force is true
POST /api/doc/delete {id}        -> {trashed: [...]}                      (macOS Trash)
POST /api/docs/cleanup {days, dry_run} -> {would_delete|deleted: [meta...]}
POST /api/history {doc, event, text}   409 when event.n does not follow the last one (edited in another tab)
     appends the event and writes the current text to out/edited/<doc>.<lang>.md
     (store documents: data/docs/<id>/history.jsonl and edited.<lang>.md; see docstore),
     so `python3 -m prose_quorum.build out/edited/mentoring.en.md` re-measures your edits.

Only this machine is served: a request must name 127.0.0.1 or localhost as its Host (a hostname pointed at
127.0.0.1 is refused), and a POST that carries an Origin must come from this server's own pages.
Any POST may carry "job": an id the page makes up, to be able to cancel it.
"""
if __package__ in (None, ""):  # run as a script (python prose_quorum/x.py): make the package importable
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from prose_quorum import docstore
from prose_quorum.files import append_jsonl, read_jsonl

root = Path(__file__).resolve().parent.parent  # the checkout
HIST, EDITED = root / "history", root / "out/edited"
SAFE = re.compile(r"^[\w-]{1,64}\Z")


def _paragraphs(text) -> bool:
    """Is this the document string or the paragraph list the editor already keeps in memory?

    Both routes accept either. A joined string cannot carry an empty paragraph, so the page
    sends the list and the paragraph indices in a finding stay the ones the DOM uses.
    """
    return isinstance(text, str) or (isinstance(text, list) and all(isinstance(x, str) for x in text))


LOCAL = ("127.0.0.1", "localhost", "[::1]")
_SHAPE = {"lock": threading.Lock(), "body": None}
STARTED = time.time()
# Frozen at import, like STARTED: this must describe the code THIS process is
# running, not the code on disk now. Computed per request it would always match
# disk, and the app's "started before serve.py changed" check could never fire.
CODE_MTIME = max(p.stat().st_mtime for p in (root / "prose_quorum").glob("*.py"))


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".html": "text/html; charset=utf-8",
                      ".md": "text/markdown; charset=utf-8", ".json": "application/json; charset=utf-8"}
    # A client that announces a body and never sends it held its thread forever: `rfile.read` and
    # `_drain` both block on the socket. ThreadingHTTPServer with daemon threads means this costs a
    # thread per stalled request rather than the server, but a browser tab left mid-POST would do it
    # every time. 30 s is far longer than any real request on localhost.
    timeout = 30

    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(root / "out"), **k)

    def log_message(self, *a):
        pass

    # Static files and the baked pages go out through SimpleHTTPRequestHandler, not `_json`/`_html`,
    # so a tab closed mid-download printed a BrokenPipeError from `end_headers`/`copyfile` on stderr.
    # Guarded here: a client that left cannot be told anything, and its traceback buries real errors.
    def send_head(self):
        try:
            return super().send_head()
        except OSError:
            return None

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except OSError:
            pass

    def _json(self, code, obj) -> bool:
        """Answer with JSON. False if the client was already gone.

        Guarded here rather than at each call site: a browser tab closed mid-request turns any reply
        into BrokenPipeError, and a traceback on stderr per closed tab buries the errors that matter.
        Every JSON reply in this server goes through here — the API routes, the 403s and the 404s — so
        one guard covers them all. The hand-written HTML replies (`_html`) share it.
        """
        try:
            # inside the try, not before it: a lone surrogate from the request text is accepted by
            # `json.loads` and then fails to encode, and the caller has already written nothing, so
            # answering with an error beats a UnicodeEncodeError out of the handler thread.
            body = json.dumps(obj, ensure_ascii=False).encode()
        except (UnicodeEncodeError, ValueError, TypeError):
            code, body = 400, b'{"error": "unencodable text"}'
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:                     # broken pipe, connection reset, socket timeout
            return False
        return True

    def _html(self, code, body: bytes, cache="no-store") -> bool:
        """Same guard as `_json` for the hand-written HTML replies."""
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            return False
        return True

    MAX_BODY = 8 * 1024 * 1024      # a document, not a disk

    def _body(self):
        """The request body as a dict, or None after answering 400/413.

        Every POST route went through `json.loads(self.rfile.read(int(Content-Length)))`
        unguarded, so a body that was not an object raised out of the handler, the
        thread died with a traceback on stderr and the client saw a closed connection
        instead of an error. `Content-Length: -1` blocked forever. The two lint
        routes take whatever text the browser sends, so they also need the ceiling:
        8 MB is already about four million Cyrillic characters, far past any page.

        The 413 is answered only after the body is drained, and that is not politeness:
        answering while the client is still writing makes the server close the socket
        under an unsent body, and the client sees `BrokenPipeError` / "Remote end closed"
        instead of the 413 it was given. Draining is capped, so a hostile Content-Length
        cannot make the server read forever; past the cap the rest of the body is left
        unread and the connection ends after the reply (HTTP/1.0 closes it anyway).
        """
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            n = -1
        if n < 0:
            self._say(400, {"error": "bad content-length"})
            return None
        if n > self.MAX_BODY:
            self._drain(n)
            self._say(413, {"error": f"body over {self.MAX_BODY // (1024 * 1024)} MB"})
            return None
        body = None
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except OSError:                     # the socket timed out or the client vanished
            self._say(408, {"error": "request timeout"})
            return None
        except RecursionError:
            # `[[[[...` nests past the parser's own recursion limit and raises, not `ValueError`.
            # Left uncaught it escaped the handler and closed the connection with a traceback.
            self._say(400, {"error": "bad json"})
            return None
        except ValueError:
            self._say(400, {"error": "bad json"})
            return None
        if not isinstance(body, dict):
            self._say(400, {"error": "bad json"})
            return None
        return body

    def _drain(self, n: int) -> bool:
        """Read and drop up to `n` bytes so an error response can be read. False if it gave up."""
        cap = 4 * self.MAX_BODY
        if n > cap:
            return False
        left = n
        try:
            while left > 0:
                chunk = self.rfile.read(min(left, 1 << 16))
                if not chunk:
                    return False
                left -= len(chunk)
        except OSError:                     # a stalled client must not hold the thread
            return False
        return True

    def _say(self, code, obj) -> bool:
        """Named for the call sites that read the answer: did it arrive? `_json` does the guarding."""
        return self._json(code, obj)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        super().end_headers()

    def _local(self):
        """Is this request addressed to this machine by its own name? A web page can point its own hostname at
        127.0.0.1 after it has loaded and then counts as same-origin here; its Host header still says who it is."""
        host = self.headers.get("Host")
        return host is None or re.sub(r":\d+$", "", host.strip().lower()) in LOCAL

    def _guard(self, handle):
        """Run a handler; an unexpected error is answered with a 500 instead of a dropped connection."""
        if not self._local():
            return self._json(403, {"error": "this server only answers as 127.0.0.1 or localhost"})
        try:
            return handle()
        except OSError as e:
            if isinstance(e, (BrokenPipeError, ConnectionError, TimeoutError)):
                return None                     # the client left
            traceback.print_exc()
            return self._json(500, {"error": str(e)[:300]})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._json(500, {"error": f"{type(e).__name__}: {e}"[:300]})

    def do_GET(self):
        return self._guard(self._get)

    def do_HEAD(self):
        return self._guard(super().do_HEAD)

    def _get(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._page("home.html")
        elif u.path == "/example":
            return self._example_page()
        elif u.path == "/shape.json":
            return self._shape_json()
        elif u.path.startswith("/d/"):
            return self._doc_page(u.path[3:])
        elif u.path == "/api/docs":
            return self._json(200, docstore.list_docs())
        elif u.path == "/api/health":
            return self._json(200, self._health())
        elif u.path == "/api/doc":
            doc = parse_qs(u.query).get("id", [""])[0]
            meta = docstore.get(doc)
            if not meta:
                return self._json(404, {"error": "no such document"})
            return self._json(200, {"meta": meta, "text": docstore.current_text(doc)})
        elif u.path in ("/experiments", "/experiments.html"):
            return self._page("experiments.html")
        elif u.path == "/api/experiments":
            return self._json(200, self._experiments())
        elif u.path == "/api/experiment":
            q = parse_qs(u.query)
            name, text = q.get("name", [""])[0], q.get("text", [""])[0]
            if not SAFE.match(name) or not (root / "experiments" / name / "spec.json").exists():
                return self._json(404, {"error": "no such experiment"})
            if text:
                return self._json(200, self._experiment_text(name, text))
            from prose_quorum import experiment
            return self._json(200, experiment.summary(name))
        elif u.path in ("/models", "/models.html"):
            return self._page("models.html")
        elif u.path == "/api/models":
            from prose_quorum import models
            return self._json(200, models.listing())
        elif u.path == "/api/setup":
            from prose_quorum import models
            return self._json(200, models.setup_status())
        elif u.path == "/api/agents":
            from prose_quorum.acp import agents
            from prose_quorum.review import lenses, templates
            return self._json(200, {"lenses": [{"id": k, "label": v["label"], "lang": v["lang"]} for k, v in lenses().items()],"agents": [{"id": k, "label": v["label"], "panel": v["panel"], "default": v["default"]} for k, v in agents().items() if v["enabled"]],
                                    "templates": [{"id": k, "label": v["label"], "agent": v["meta"].get("agent")} for k, v in templates().items()]})
        elif u.path == "/api/reviews":
            doc = parse_qs(u.query).get("doc", [""])[0]
            if not SAFE.match(doc):
                return self._json(400, {"error": "bad doc"})
            return self._json(200, read_jsonl(docstore.reviews_path(doc)))
        elif u.path == "/api/history":
            doc = parse_qs(u.query).get("doc", [""])[0]
            if not SAFE.match(doc):
                return self._json(400, {"error": "bad doc"})
            return self._json(200, read_jsonl(docstore.history_path(doc)))
        return super().do_GET()

    def _page(self, name):
        """A page of its own from web/, with the shared styles inlined."""
        html = (root / "web" / name).read_text(encoding="utf-8")
        return self._html(200, html.replace("/*__UI__*/", (root / "web/ui.css").read_text(encoding="utf-8")).encode())

    def _shape_json(self):
        """out/shape.json when `shape.py rarity` has written one, else the pool alone from the shipped features,
        so a fresh install has the rarity panel too. Computed once per process (well under a second)."""
        f = root / "out" / "shape.json"
        if f.exists():
            return super().do_GET()
        with _SHAPE["lock"]:
            if _SHAPE["body"] is None:
                try:
                    from prose_quorum.shape import pool_summary
                    _SHAPE["body"] = pool_summary()
                except (ImportError, ValueError, OSError) as e:     # no numpy, or no pool
                    return self._json(404, {"error": f"structural rarity is not available: {e}"[:300]})
        return self._json(200, _SHAPE["body"])

    def _health(self):
        """Which server is answering, from which checkout, running which code.

        Deliberately imports nothing but stdlib: a broken agents.json or an
        unreadable model config must not make a live server look dead.
        """
        return {"root": str(root), "pid": os.getpid(), "started": STARTED,
                "code_mtime": CODE_MTIME}

    def _example_page(self):
        """`/example` renders the mentoring page from template.html, not the stale out/mentoring-lens.html.

        render() bakes the current template and ui.css with the same payload build.py writes;
        write=False keeps the page load from rewriting out/metrics.json and out/clean/.
        """
        from prose_quorum import build
        files = [root / "data/mentoring.en.md", root / "data/mentoring.ru.md"]
        files = [f for f in files if f.exists()]
        if not files:
            return self._html(404, b'<!doctype html><meta charset=utf-8><title>Not found</title>'
                                   b'<p>No mentoring text in data/. <a href="/models">Models</a></p>')
        data = build.payload(files, "mentoring", with_annotations=True, write=False)
        self._html(200, build.render(data).encode())

    def _doc_page(self, doc_id):
        meta = docstore.touch(doc_id)
        if not meta:
            body = b"<!doctype html><meta charset=utf-8><title>Not found</title><p>No such document. <a href=\"/\">Back</a></p>"
            code = 404
        else:
            from prose_quorum import build
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / f"{doc_id}.{meta['lang']}.md"
                f.write_text(docstore.page_state(doc_id), encoding="utf-8")   # the page replays the history over it
                data = build.payload([f], doc_id, with_annotations=False)
            for m in data["metrics"]:
                m["file"] = f"{doc_id}.{m['lang']}.md"
            data["meta"] = meta
            body, code = build.render(data).encode(), 200
        self._html(code, body)

    def _doc_api(self, path):
        body = self._body()
        if body is None:
            return
        if path == "/api/doc":
            try:
                meta = docstore.create(body.get("text"), body.get("title"), body.get("lang"), body.get("path"),
                                       body.get("origin") or "paste")
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            return self._json(200, {"id": meta["id"], "url": f"/d/{meta['id']}", "meta": meta})
        if path == "/api/docs/cleanup":
            days = body.get("days")
            if not isinstance(days, (int, float)) or isinstance(days, bool) or days < 0:
                return self._json(400, {"error": "bad days"})
            metas = {m["id"]: m for m in docstore.stale(days)}
            res = docstore.cleanup(days, dry_run=body.get("dry_run", True) is not False)
            key = next(iter(res))
            return self._json(200, {key: [metas[i] for i in res[key] if i in metas]})
        meta = docstore.get(body.get("id"))
        if not meta:
            return self._json(404, {"error": "no such document"})
        if path == "/api/doc/delete":
            return self._json(200, {"trashed": docstore.delete(meta["id"])})
        # /api/doc/save
        if not meta.get("path"):
            return self._json(409, {"error": "document has no source file"})
        if body.get("path") != meta["path"]:
            return self._json(400, {"error": "path does not match the document's source file"})
        try:
            return self._json(200, docstore.save(meta["id"], force=body.get("force") is True))
        except docstore.Conflict as e:
            return self._json(409, {"error": str(e), "changed": True})
        except OSError as e:
            return self._json(500, {"error": str(e)})

    def _foreign(self):
        """A POST from a web page on another origin (any site open in the browser could otherwise
        create a document pointing at a file and save over it). Browsers always send Origin with a POST, so it has to
        be exactly this server: a page on another localhost port is another program. CLI/MCP clients send none."""
        o = self.headers.get("Origin")
        return o is not None and o.lower() != f"http://{self.headers.get('Host', '').strip().lower()}"

    def _models_api(self, path):
        """Model list edits (models.py validates and backs up). No route here ever takes or returns a key, and none
        takes a command to run: a custom command is added by editing agents.json."""
        from prose_quorum import models
        from prose_quorum.acp import ACPError
        b = self._body()
        if b is None:
            return
        try:
            if path == "/api/models/test":
                return self._json(200, models.test(str(b.get("id", ""))))
            if path == "/api/models/available":
                return self._json(200, models.available(str(b.get("runner", ""))))
            op, i = b.get("op"), str(b.get("id", ""))
            if b.get("cmd") is not None or b.get("runner") == "custom":
                return self._json(400, {"error": "a custom command can only be added by editing agents.json"})
            if op == "add":
                models.add(i, b.get("runner"), b.get("model") or None, b.get("label") or None)
            elif op == "update":
                models.update(i, **{k: b[k] for k in ("label", "enabled", "panel", "default", "model") if k in b})
            elif op == "remove":
                models.remove(i)
            elif op == "panel":
                models.set_panel([str(x) for x in b.get("ids") or []])
            else:
                return self._json(400, {"error": "op is add, update, remove or panel"})
        except (ValueError, TypeError) as e:
            return self._json(400, {"error": str(e)})
        except (ACPError, OSError) as e:
            return self._json(502, {"error": str(e)})
        return self._json(200, models.listing())

    def do_POST(self):
        return self._guard(self._post)

    def _cancel(self):
        from prose_quorum import acp
        body = self._body()
        if body is None:
            return
        return self._json(200, {"cancelled": acp.cancel(str(body.get("job", "")))})

    def _as_job(self, body, fn):
        """Run fn as the cancellable job the request names. A cancelled one is answered 409 {cancelled: true}."""
        from prose_quorum import acp
        j = body.get("job")
        try:
            with acp.job(j if isinstance(j, str) and SAFE.match(j) else None):
                return self._json(200, fn())
        except acp.Cancelled:
            return self._json(409, {"error": "cancelled", "cancelled": True})
        except Exception as e:  # noqa: BLE001 - an agent can fail in any way; the page shows the reason
            return self._json(502, {"error": str(e)[:300] or type(e).__name__})

    def _post(self):
        if self._foreign():
            return self._json(403, {"error": "cross-origin request refused"})
        if urlparse(self.path).path == "/api/cancel":
            return self._cancel()
        if urlparse(self.path).path in ("/api/doc", "/api/doc/save", "/api/doc/delete", "/api/docs/cleanup"):
            return self._doc_api(urlparse(self.path).path)
        if urlparse(self.path).path in ("/api/models", "/api/models/test", "/api/models/available"):
            return self._models_api(urlparse(self.path).path)
        if urlparse(self.path).path == "/api/review":
            return self._review()
        if urlparse(self.path).path == "/api/consortium":
            return self._consortium()
        if urlparse(self.path).path == "/api/shape":
            return self._shape()
        if urlparse(self.path).path == "/api/metrics":
            return self._metrics()
        if urlparse(self.path).path == "/api/lint":
            return self._lint()
        if urlparse(self.path).path == "/api/detect":
            return self._detect()
        if urlparse(self.path).path == "/api/evaluate":
            return self._evaluate()
        if urlparse(self.path).path == "/api/judgment":
            return self._judgment()
        if urlparse(self.path).path == "/api/diagnose":
            return self._diagnose()
        if urlparse(self.path).path == "/api/structure-suggest":
            return self._structure_suggest()
        if urlparse(self.path).path != "/api/history":
            return self._json(404, {"error": "not found"})
        body = self._body()
        if body is None:
            return
        doc, ev, text = body.get("doc", ""), body.get("event", {}), body.get("text")
        if not isinstance(ev, dict):
            return self._json(400, {"error": "bad event"})
        if not SAFE.match(str(doc)) or not SAFE.match(str(ev.get("lang", ""))):
            return self._json(400, {"error": "bad doc or lang"})
        try:
            docstore.append_event(str(doc), ev["lang"], ev, text if isinstance(text, str) else None)
        except docstore.Conflict as e:
            return self._json(409, {"error": str(e)})
        except UnicodeEncodeError:
            return self._json(400, {"error": "unencodable text"})
        return self._json(200, {"ok": True, "n": ev["n"]})

    def _consortium(self):
        from prose_quorum.acp import agents
        from prose_quorum.review import consortium, lenses, templates
        body = self._body()
        if body is None:
            return
        doc, lang, ids, tpl, pars, lens = (body.get(k) for k in ("doc", "lang", "agents", "template", "paragraphs", "lens"))
        if not (SAFE.match(str(doc)) and SAFE.match(str(lang)) and isinstance(ids, list) and 1 <= len(ids) <= 8
                and all(isinstance(a, str) and a in agents() for a in ids) and isinstance(tpl, str) and tpl in templates()
                and isinstance(pars, list) and all(isinstance(x, str) for x in pars)
                and (not lens or (isinstance(lens, str) and lens in lenses()))):
            return self._json(400, {"error": "bad request"})
        from prose_quorum import acp
        j = body.get("job")
        with acp.job(j if isinstance(j, str) and SAFE.match(j) else None):
            out = consortium(list(dict.fromkeys(ids)), tpl, doc, lang, pars, lens_id=lens or None)
        return self._json(200 if out["runs"] else 502, out)

    def _shape(self):
        """Structural rarity of the working text against data/pool (3 extraction passes per new text, then cached)."""
        from prose_quorum.shape import score_text
        body = self._body()
        if body is None:
            return
        text, label = body.get("text"), str(body.get("label", "working copy"))[:40]
        if not isinstance(text, str) or not text.strip():
            return self._json(400, {"error": "bad request"})
        return self._as_job(body, lambda: score_text(text, name=label))

    def _experiments(self):
        out = []
        for f in sorted((root / "experiments").glob("*/spec.json")):
            s = json.loads(f.read_text())
            n = len(list((f.parent / "cells").glob("*.json"))) if (f.parent / "cells").exists() else 0
            out.append({"name": s["name"], "created": s.get("created"), "texts": len(s["texts"]), "arms": len(s["arms"]), "cells": n})
        return out

    def _experiment_text(self, name, tid):
        """One test text: the AI original, the human original, and every arm's output (for the side-by-side view)."""
        from prose_quorum import experiment
        d = root / "experiments" / name
        spec = json.loads((d / "spec.json").read_text())
        src = next((t for t in spec["texts"] if experiment.text_id(t) == tid), None)
        if not src:
            return {"error": "no such text"}
        arms = {}
        for arm in spec["arms"]:
            f = d / "cells" / f"{tid}__{arm['id']}.json"
            if f.exists():
                arms[arm["id"]] = json.loads(f.read_text())
        return {"text": tid, "source": src, "original": experiment.join(experiment.pars_of((root / src).read_text())),
                "human": experiment.join(experiment.pars_of(experiment.human_of(root / src).read_text())),
                "arms": arms, "labels": {a["id"]: a["label"] for a in spec["arms"]}}

    def _judgment(self):
        """A blind pairwise pick: {name, text, a, b, winner: a|b|tie}. Arms are ids, or "human" for the original."""
        from datetime import datetime, timezone
        body = self._body()
        if body is None:
            return
        name = str(body.get("name", ""))
        if not SAFE.match(name) or body.get("winner") not in ("a", "b", "tie") or not (root / "experiments" / name).exists():
            return self._json(400, {"error": "bad request"})
        rec = {k: body.get(k) for k in ("text", "a", "b", "winner", "criterion")}
        rec["t"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        append_jsonl(root / "experiments" / name / "judgments.jsonl", rec)
        return self._json(200, {"ok": True})

    def _diagnose(self):
        """Which structural choices of this text are AI-typical in data/pool (shape.diagnose_text)."""
        from prose_quorum.shape import diagnose_text
        body = self._body()
        if body is None:
            return
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return self._json(400, {"error": "bad request"})
        return self._as_job(body, lambda: diagnose_text(text))

    def _structure_suggest(self):
        """Draft one structural edit for one flagged choice; the viewer shows it, the author decides."""
        from prose_quorum.shape import suggest_structural_edit
        body = self._body()
        if body is None:
            return
        pars, flag = body.get("paragraphs"), body.get("flag")
        if not (isinstance(pars, list) and all(isinstance(x, str) for x in pars) and isinstance(flag, dict)
                and all(k in flag for k in ("question", "value", "type", "ai", "human"))):
            return self._json(400, {"error": "bad request"})
        return self._as_job(body, lambda: suggest_structural_edit(pars, flag))

    def _lint(self):
        """humanizer-ru's deterministic gate for Russian: errors, warnings, verdict.

        Never returns a fix — the linter finds, the author fixes. Non-Russian is
        skipped rather than run, because every rule here is Russian-specific.
        """
        from prose_quorum.humanizer.lint import lint_text
        body = self._body()
        if body is None:
            return
        text, lang = body.get("text"), str(body.get("lang", ""))
        if not _paragraphs(text):
            return self._say(400, {"error": "bad request"})
        if lang != "ru":
            return self._say(200, {"skipped": True})
        # linting a few megabytes takes seconds, and `_json` already swallows the write error when the
        # client closed the tab meanwhile — no guard needed here beyond that.
        return self._say(200, lint_text(text, lang))

    def _detect(self):
        """The same gate, plus the over-correction hint. Still read-only: no rewrite, no event."""
        from prose_quorum.humanizer.lint import detect
        body = self._body()
        if body is None:
            return
        text, lang = body.get("text"), str(body.get("lang", ""))
        if not _paragraphs(text):
            return self._say(400, {"error": "bad request"})
        if lang != "ru":
            return self._say(200, {"skipped": True})
        return self._say(200, detect(text, lang))

    def _evaluate(self):
        """Quick read of any text, no document needed: pipeline.evaluate(mode="quick"). Local metrics only,
        no model calls, nothing stored. The native app's check shortcut uses it."""
        from prose_quorum import pipeline
        body = self._body()
        if body is None:
            return
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return self._json(400, {"error": "no text to check"})
        try:
            return self._json(200, pipeline.evaluate(text, mode="quick"))
        except ValueError as e:
            return self._json(400, {"error": str(e)})

    def _metrics(self):
        """Re-measure the working text with the same metrics.analyse() build.py uses."""
        import tempfile
        from prose_quorum.metrics import analyse
        body = self._body()
        if body is None:
            return
        doc, lang, text = body.get("doc", ""), body.get("lang", ""), body.get("text")
        if not (SAFE.match(str(doc)) and SAFE.match(str(lang)) and isinstance(text, str)):
            return self._json(400, {"error": "bad request"})
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / f"{doc}.{lang}.md"
            f.write_text(text)
            out = analyse(f)
        out["file"] = f"working copy of {doc}.{lang}"
        return self._json(200, out)

    def _review(self):
        from prose_quorum.acp import agents
        from prose_quorum.review import lenses, review, templates
        body = self._body()
        if body is None:
            return
        doc, lang, agent, tpl, pars, lens = (body.get(k) for k in ("doc", "lang", "agent", "template", "paragraphs", "lens"))
        if not (SAFE.match(str(doc)) and SAFE.match(str(lang)) and isinstance(agent, str) and agent in agents()
                and isinstance(tpl, str) and tpl in templates()
                and isinstance(pars, list) and all(isinstance(x, str) for x in pars)
                and (not lens or (isinstance(lens, str) and lens in lenses()))):
            return self._json(400, {"error": "bad request"})
        return self._as_job(body, lambda: review(agent, tpl, doc, lang, pars, lens_id=lens or None))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # The default backlog is 5, and one page load is a dozen requests: `GET /` fetches the page, the
    # CSS and a lint POST, so a fast reload or two tabs overflowed it and the kernel refused the
    # connection — 14 of 200 concurrent `/d/<id>` loads died as `RemoteDisconnected` with nothing in
    # the log, which reads as a crash. Only the listening queue is widened; the work per request is
    # unchanged.
    request_queue_size = 128


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"http://127.0.0.1:{port}/  (history in {HIST})")
    # Started by the Mac app or launchd, this process has a bare PATH; find claude/codex/pi now, not mid-review.
    from prose_quorum import clipath
    threading.Thread(target=lambda: print("PATH +", clipath.ensure_path() or "nothing", flush=True), daemon=True).start()
    Server(("127.0.0.1", port), Handler).serve_forever()
