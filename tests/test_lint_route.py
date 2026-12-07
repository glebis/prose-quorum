"""POST /api/lint — humanizer-ru's gate for Russian text.

Run: python3 -m unittest tests.test_lint_route -v
"""
import json
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LintRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "prose_quorum" / "serve.py"), str(cls.port)],
            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/api/health", timeout=1)
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("server did not come up")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)

    def post(self, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_russian_dash_is_reported(self):
        code, body = self.post("/api/lint", {"text": "Москва — столица.", "lang": "ru"})
        self.assertEqual(code, 200)
        self.assertEqual(body["errors"], 1)
        self.assertEqual(body["verdict"], "review")
        item = next(i for i in body["items"] if i["kind"] == "ERROR")
        self.assertEqual(item["fix"], None)

    def test_clean_russian_text(self):
        code, body = self.post("/api/lint", {"text": "Вчера мы ходили в парк и ели мороженое.", "lang": "ru"})
        self.assertEqual((code, body["verdict"], body["items"]), (200, "clean", []))

    def test_english_is_skipped(self):
        code, body = self.post("/api/lint", {"text": "Moscow — the capital.", "lang": "en"})
        self.assertEqual((code, body), (200, {"skipped": True}))

    def test_missing_lang_is_skipped_not_run(self):
        code, body = self.post("/api/lint", {"text": "Москва — столица."})
        self.assertEqual((code, body), (200, {"skipped": True}))

    def test_non_string_text_is_rejected(self):
        code, body = self.post("/api/lint", {"text": None, "lang": "ru"})
        self.assertEqual((code, body), (400, {"error": "bad request"}))

    def test_a_paragraph_list_keeps_its_own_indices(self):
        # The page sends the list it renders from. Joined with blank lines, an empty paragraph
        # vanishes and every index after it shifts by one — findings would point at the wrong
        # paragraph, and an "edited" badge would land on a finding nobody touched.
        code, body = self.post("/api/lint", {"text": ["Первый абзац.", "", "Это не просто курс, а школа."], "lang": "ru"})
        self.assertEqual(code, 200)
        self.assertEqual([i["p"] for i in body["items"]], [2])

    def test_a_list_of_non_strings_is_rejected(self):
        self.assertEqual(self.post("/api/lint", {"text": [1, 2], "lang": "ru"}), (400, {"error": "bad request"}))

    def test_malformed_json_answers_instead_of_dying(self):
        # An unguarded json.loads raised out of the handler: the thread died with a traceback and
        # the browser saw a closed connection rather than an error it could show.
        for body in (b"{not json", b"[1,2]", b"\"text\""):
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/lint", data=body,
                                         headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(cm.exception.code, 400)

    def test_detect_is_the_gate_plus_one_key(self):
        body = {"text": "Москва — столица.", "lang": "ru"}
        _, gate = self.post("/api/lint", body)
        _, both = self.post("/api/detect", body)
        self.assertIn("over_corrected", both)
        del both["over_corrected"]
        self.assertEqual(gate, both)

    def test_detect_validates_like_lint(self):
        self.assertEqual(self.post("/api/detect", {"text": None, "lang": "ru"}), (400, {"error": "bad request"}))
        self.assertEqual(self.post("/api/detect", {"text": "Moscow — the capital.", "lang": "en"}),
                         (200, {"skipped": True}))


    def test_a_bad_history_event_answers_400(self):
        # `event` was taken as a dict without checking: {"doc": "x", "event": 5} raised out of the
        # handler and the client saw a closed connection instead of the 400 it had earned.
        for ev in (5, [], "x"):
            self.assertEqual(self.post("/api/history", {"doc": "x", "event": ev})[0], 400)

    def test_an_oversized_body_is_refused(self):
        # The 413 has to survive the trip: answering before the body is drained closed the socket
        # under the client's own write, and it saw BrokenPipeError rather than the response.
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/lint",
                                     data=b"x" * (8 * 1024 * 1024 + 1),
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=40)
        self.assertEqual(cm.exception.code, 413)


if __name__ == "__main__":
    unittest.main()
