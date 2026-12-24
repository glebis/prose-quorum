"""serve.py over HTTP: who may call it, and that every request gets an answer.

Run: python3 -m unittest tests.test_serve -v
Runs a copy of the checkout, so documents, agents.json and logs of this one are not touched.
"""
import http.client
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE = """import sys, time, json
s = sys.stdin.read()
time.sleep(float(sys.argv[1]))
print('```json\\n' + json.dumps([{"p": 0, "quote": "leverage", "cat": "ai_tone", "sev": 2, "fix": "use"}]) + '\\n```')
"""


class Serve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "copy"
        cls.root.mkdir()
        skip = shutil.ignore_patterns("__pycache__", "docs", "human", "ai", ".git")
        for name in ("prose_quorum", "data", "web"):
            shutil.copytree(ROOT / name, cls.root / name, ignore=skip)
        (cls.root / "fake.py").write_text(FAKE)
        cls.agents = {k: {"label": k, "mode": "print", "cmd": [sys.executable, str(cls.root / "fake.py"), s]}
                      for k, s in (("fast", "0"), ("slow", "40"))}
        (cls.root / "agents.json").write_text(json.dumps(cls.agents))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.proc = subprocess.Popen([sys.executable, str(cls.root / "prose_quorum/serve.py"), str(cls.port)], cwd=cls.root,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(150):
            try:
                cls.call("GET", "/api/health")
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("server did not come up")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)
        cls.tmp.cleanup()

    @classmethod
    def call(cls, method, path, body=None, timeout=30, **headers):
        c = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=timeout)
        try:
            c.request(method, path, None if body is None else json.dumps(body).encode(),
                      {"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}})
            r = c.getresponse()
            raw = r.read().decode()
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, raw
        finally:
            c.close()

    def doc(self, text="We leverage words here, and then some more of them.\n\nA second paragraph follows it."):
        return self.call("POST", "/api/doc", {"text": text})[1]["id"]

    # ---- who may call
    def test_only_this_machines_own_names_are_answered(self):
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1.evil.example", "localhost.evil.example"):
            for m, p in (("GET", "/api/docs"), ("GET", "/"), ("HEAD", "/"), ("POST", "/api/doc")):
                self.assertEqual(self.call(m, p, Host=host)[0], 403, (host, m, p))
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", "LOCALHOST"):
            self.assertEqual(self.call("GET", "/api/docs", Host=host)[0], 200, host)

    def test_a_post_must_come_from_this_server_exactly(self):
        body = {"text": "Some words that make a sentence.", "lang": "en"}
        for origin in ("http://localhost:3000", "http://127.0.0.1", f"http://localhost:{self.port}", "https://evil.example", "null",
                       f"https://127.0.0.1:{self.port}"):
            self.assertEqual(self.call("POST", "/api/lint", body, Origin=origin)[0], 403, origin)
        self.assertEqual(self.call("POST", "/api/lint", body, Origin=f"http://127.0.0.1:{self.port}")[0], 200)
        self.assertEqual(self.call("POST", "/api/lint", body)[0], 200)          # the CLI and the MCP server send none

    def test_no_request_can_choose_a_command(self):
        before = (self.root / "agents.json").read_text()
        for b in ({"op": "add", "id": "x", "runner": "custom", "cmd": ["touch", "/tmp/x"]},
                  {"op": "add", "id": "x", "runner": "custom"},
                  {"op": "update", "id": "fast", "cmd": ["touch", "/tmp/x"]}):
            self.assertEqual(self.call("POST", "/api/models", b)[0], 400)
        self.assertEqual((self.root / "agents.json").read_text(), before)

    # ---- every request is answered
    def test_odd_requests_get_an_error_not_a_dropped_connection(self):
        d = self.doc()
        for path, body, want in (
                ("/api/review", {"doc": d, "lang": "en", "agent": ["fast"], "template": "de-ai", "paragraphs": ["x"]}, 400),
                ("/api/review", {"doc": d, "lang": "en", "agent": "fast", "template": {}, "paragraphs": ["x"]}, 400),
                ("/api/consortium", {"doc": d, "lang": "en", "agents": [["fast"]], "template": "de-ai", "paragraphs": ["x"]}, 400),
                ("/api/metrics", {"doc": d, "lang": "en", "text": ""}, 200),
                ("/api/metrics", {"doc": d, "lang": "en", "text": "# Only a heading"}, 200),
                ("/api/evaluate", {"text": "---\nabc"}, 200),
                ("/api/evaluate", {"text": "# Only a heading"}, 200),
                ("/api/doc", {"text": "A sentence that is long enough.", "title": 5}, 400),
                ("/api/doc/delete", {"id": ["x"]}, 404),
                ("/api/history", {"doc": d, "event": {"lang": "en", "type": "edit", "p": 0, "after": "\ud800"}, "text": "\ud800"}, 400)):
            self.assertEqual(self.call("POST", path, body)[0], want, (path, body))
        rule = self.doc("---\n\nA page that opens with a rule, not with frontmatter.")
        self.assertEqual(self.call("GET", f"/d/{rule}")[0], 200)

    def test_a_second_tab_is_told_not_overwritten(self):
        d = self.doc()
        ev = {"n": 1, "type": "edit", "lang": "en", "p": 0, "after": "Tab A."}
        self.assertEqual(self.call("POST", "/api/history", {"doc": d, "event": ev, "text": "Tab A.\n"})[0], 200)
        self.assertEqual(self.call("POST", "/api/history", {"doc": d, "event": {**ev, "after": "Tab B."}, "text": "Tab B.\n"})[0], 409)
        self.assertEqual(self.call("GET", f"/api/doc?id={d}")[1]["text"], "Tab A.\n")

    def test_saving_over_a_changed_file_needs_a_yes(self):
        f = self.root / "post.md"
        f.write_text("A sentence that is long enough to open.\n")
        d = self.call("POST", "/api/doc", {"text": f.read_text(), "path": str(f), "origin": "file"})[1]["meta"]
        f.write_text("Changed elsewhere.\n")
        code, body = self.call("POST", "/api/doc/save", {"id": d["id"], "path": d["path"]})
        self.assertEqual((code, body["changed"]), (409, True))
        self.assertEqual(self.call("POST", "/api/doc/save", {"id": d["id"], "path": d["path"], "force": True})[0], 200)

    # ---- pages and jobs
    def test_the_start_page_the_example_and_the_pool_work_on_a_fresh_copy(self):
        self.assertIn("Recent documents", self.call("GET", "/")[1])
        self.assertIn("Example: mentoring page", self.call("GET", "/example")[1])
        code, body = self.call("GET", "/shape.json")
        self.assertEqual((code, body["targets"]), (200, []))
        self.assertIn("human", body["groups"])

    def test_a_running_review_can_be_cancelled(self):
        d, got = self.doc(), []
        body = {"doc": d, "lang": "en", "agent": "slow", "template": "de-ai", "paragraphs": ["We leverage words."], "job": "j-1"}
        t = threading.Thread(target=lambda: got.append(self.call("POST", "/api/review", body)))
        t0 = time.time()
        t.start()
        time.sleep(1)
        self.assertEqual(self.call("POST", "/api/cancel", {"job": "j-1"}), (200, {"cancelled": True}))
        t.join(10)
        self.assertLess(time.time() - t0, 10)
        self.assertEqual((got[0][0], got[0][1]["cancelled"]), (409, True))
        self.assertEqual(self.call("GET", f"/api/reviews?doc={d}")[1], [])
        code, rec = self.call("POST", "/api/review", {**body, "agent": "fast"})
        self.assertEqual((code, len(rec["items"])), (200, 1))


if __name__ == "__main__":
    unittest.main()
