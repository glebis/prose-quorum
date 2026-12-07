"""models.py: the agents.json editor behind /models, the MCP model tools and `prose.py models`.

Run: python3 -m unittest tests.test_models -v
Works on a temp copy of agents.json; never calls a model or reads a key.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from prose_quorum import models  # noqa: E402

BASE = {
    "claude": {"label": "Claude", "cmd": ["./.acp/node_modules/.bin/claude-agent-acp"], "billing": "subscription"},
    "gemini-argon": {"label": "Gemini 4 Argon", "cmd": ["gemini", "--acp", "-m", "gemini-4-argon"], "auth": "gemini-api-key",
                     "secrets": ["GEMINI_API_KEY"], "billing": "api", "model": "gemini-4-argon"},
    "pi-deepseek": models.entry("pi", "~deepseek/deepseek-pro-latest", "DeepSeek V4 Pro (pi)"),
    "codex-sol": models.entry("codex", "gpt-6.2-sol", "Codex Sol"),
    "codex-astra": models.entry("codex", "gpt-6.2-astra", "Codex Astra"),
}


class Models(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.f = self.d / "agents.json"
        self.f.write_text(json.dumps(BASE))

    def tearDown(self):
        shutil.rmtree(self.d)

    def ids(self, key):
        return [m["id"] for m in models.listing(models.load(self.f)) if m[key]]

    def test_gemini_is_off_without_an_enabled_flag(self):
        self.assertNotIn("gemini-argon", self.ids("enabled"))
        self.assertIn("claude", self.ids("enabled"))

    def test_panel_falls_back_to_the_old_reviewer_list(self):
        self.assertEqual(models.panel(models.load(self.f)), ["claude", "pi-deepseek", "codex-sol", "codex-astra"])

    def test_first_panel_edit_keeps_the_others(self):
        models.update("codex-astra", path=self.f, panel=False)
        self.assertEqual(models.panel(models.load(self.f)), ["claude", "pi-deepseek", "codex-sol"])

    def test_default_and_turning_it_off(self):
        models.update("codex-sol", path=self.f, default=True)
        self.assertEqual(models.default_id(models.load(self.f)), "codex-sol")
        models.update("codex-sol", path=self.f, enabled=False)
        cfg = models.load(self.f)
        self.assertNotIn("_default", cfg)
        self.assertEqual(models.default_id(cfg), "claude")

    def test_add_fills_the_command(self):
        models.add("pi-flash", "pi", "deepseek/deepseek-flash-latest", None, path=self.f)
        e = models.load(self.f)["pi-flash"]
        self.assertEqual(e["cmd"][-1], "openrouter/deepseek/deepseek-flash-latest")
        self.assertEqual((e["mode"], e["parse"], e["billing"]), ("print", "pi-json", "api"))

    def test_new_gemini_starts_off(self):
        models.add("gemini-x", "gemini", "gemini-4-x", None, path=self.f)
        self.assertNotIn("gemini-x", self.ids("enabled"))

    def test_bad_input_leaves_the_file_alone(self):
        before = self.f.read_text()
        for bad in (lambda: models.add("Bad Id", "pi", "x/y", None, path=self.f),
                    lambda: models.add("claude", "pi", "x/y", None, path=self.f),
                    lambda: models.add("z", "nope", "x", None, path=self.f),
                    lambda: models.update("missing", path=self.f, enabled=True),
                    lambda: models.save({"_default": "gemini-argon", **BASE}, self.f)):
            with self.assertRaises(ValueError):
                bad()
        self.assertEqual(json.loads(self.f.read_text()).keys(), json.loads(before).keys())

    def test_save_backs_up(self):
        models.remove("codex-astra", path=self.f)
        baks = list(self.d.glob("agents.json.bak-*"))
        self.assertEqual(len(baks), 1)
        self.assertIn("codex-astra", json.loads(baks[0].read_text()))
        self.assertNotIn("codex-astra", models.load(self.f))

    def test_cannot_remove_the_last_model(self):
        self.f.write_text(json.dumps({"claude": BASE["claude"]}))
        with self.assertRaises(ValueError):
            models.remove("claude", path=self.f)

    def test_set_panel_turns_members_on(self):
        models.set_panel(["claude", "gemini-argon"], path=self.f)
        cfg = models.load(self.f)
        self.assertEqual(models.panel(cfg), ["claude", "gemini-argon"])

    def test_key_command_never_holds_a_value(self):
        self.assertIn("<paste key>", models.key_command("OPENROUTER_API_KEY"))

    def test_repo_file_is_valid(self):
        models.validate(models.load())


if __name__ == "__main__":
    unittest.main()
