"""Agent CLIs are found when the server runs with a bare PATH (Mac app, launchd), and a missing one is named."""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prose_quorum import acp, clipath


class BarePath(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        tool = self.bin / "fakeagent"
        tool.write_text("#!/bin/sh\ncat\n")
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
        self.env = mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"})
        self.env.start()
        clipath._done, clipath._added[:] = False, []

    def tearDown(self):
        self.env.stop()
        clipath._done, clipath._added[:] = False, []

    def test_a_cli_in_the_login_shell_path_is_found(self):
        with mock.patch.object(clipath, "shell_path", return_value=str(self.bin)):
            self.assertEqual(clipath.which("fakeagent"), str(self.bin / "fakeagent"))
            self.assertIn(str(self.bin), os.environ["PATH"].split(os.pathsep))

    def test_a_cli_in_a_known_install_folder_is_found(self):
        with mock.patch.object(clipath, "shell_path", return_value=""), \
             mock.patch.object(clipath, "KNOWN_DIRS", [str(self.bin)]):
            self.assertEqual(clipath.which("fakeagent"), str(self.bin / "fakeagent"))

    def test_print_mode_runs_a_cli_the_bare_path_cannot_see(self):
        with mock.patch.object(clipath, "shell_path", return_value=str(self.bin)):
            self.assertEqual(acp.ask_print(["fakeagent"], "hello", timeout=10), "hello")

    def test_a_missing_cli_is_named_in_the_error(self):
        with mock.patch.object(clipath, "shell_path", return_value=""), mock.patch.object(clipath, "KNOWN_DIRS", []), \
             mock.patch.object(clipath, "GLOB_DIRS", []):
            with self.assertRaises(acp.ACPError) as e:
                acp.ask_print(["no-such-agent-cli"], "hi", timeout=5)
        self.assertIn("`no-such-agent-cli` not found", str(e.exception))
        self.assertNotIn("Errno", str(e.exception))


class ShellPath(unittest.TestCase):
    def test_reads_path_from_a_shell_that_prints_noise(self):
        sh = Path(tempfile.mkdtemp()) / "noisy.sh"
        sh.write_text('#!/bin/sh\necho "welcome banner"\nPATH=/opt/x/bin:$PATH\neval "$2"\n')
        sh.chmod(0o755)
        with mock.patch.dict(os.environ, {"SHELL": str(sh)}):
            self.assertTrue(clipath.shell_path().startswith("/opt/x/bin"))


if __name__ == "__main__":
    unittest.main()
