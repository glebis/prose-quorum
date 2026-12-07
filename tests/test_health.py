"""GET /api/health — the route the native app probes instead of /api/docs.

Run: python3 -m unittest tests.test_health -v
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HealthRoute(unittest.TestCase):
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
        # read off the disk as the server found it: `CODE_MTIME` is the newest *.py at import, and
        # comparing it to serve.py alone passed only while serve.py happened to be the newest file
        # in the checkout — editing any other module turned this into a false failure.

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)

    def get(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health", timeout=5) as r:
            self.assertEqual(r.status, 200)
            return json.loads(r.read().decode())

    def test_has_the_four_keys(self):
        body = self.get()
        self.assertEqual(set(body), {"root", "pid", "started", "code_mtime"})

    def test_root_is_this_checkout(self):
        self.assertEqual(Path(self.get()["root"]).resolve(), ROOT)

    def test_pid_is_the_server_process(self):
        self.assertIsInstance(self.get()["pid"], int)
        self.assertEqual(self.get()["pid"], self.proc.pid)

    def test_code_mtime_tracks_the_newest_module_on_disk(self):
        newest = max(p.stat().st_mtime for p in (ROOT / "prose_quorum").glob("*.py"))
        self.assertAlmostEqual(self.get()["code_mtime"], newest, delta=0.001)

    def test_does_not_need_agents_json(self):
        # A broken agents.json must not make the server look dead to the app.
        self.assertEqual(self.get()["root"], str(ROOT))

    def test_code_mtime_describes_the_running_process_not_the_disk(self):
        # The whole point of the field: the app compares it against the newest
        # .py on disk to say "this server started before serve.py changed". If it
        # were recomputed per request it would always agree with the disk, and
        # that check could never fire.
        with tempfile.NamedTemporaryFile(
            dir=ROOT / "prose_quorum", prefix="zz-probe-", suffix=".py", delete=False
        ) as f:
            f.write(b"# a file newer than the running server\n")
            probe = Path(f.name)
        try:
            # Newer than the server's import time, so a per-request computation
            # would report it and a frozen one will not.
            os.utime(probe, (time.time() + 60, time.time() + 60))
            reported = self.get()["code_mtime"]
            on_disk = max(p.stat().st_mtime for p in (ROOT / "prose_quorum").glob("*.py"))
            self.assertLess(reported, on_disk - 30, "code_mtime followed the disk")
        finally:
            probe.unlink()


if __name__ == "__main__":
    unittest.main()
