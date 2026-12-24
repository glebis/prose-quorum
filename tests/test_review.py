"""Reading a model's answer, the agreement rules, model settings and stopping a model.

Run: python3 -m unittest tests.test_review -v
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from prose_quorum import acp, build, consensus, files, models, review

PAR = "We leverage synergy to empower teams across the company."


def item(who, quote, fix, **kw):
    return {"p": 0, "quote": quote, "fix": fix, "cat": "ai_tone", "sev": 2, "source": {"agent": who}, **kw}


class Answers(unittest.TestCase):
    def test_an_empty_list_is_an_answer(self):
        for text in ("[]", "```json\n[]\n```", "No issues found: []"):
            self.assertEqual(review.parse(text), [])

    def test_the_list_is_found_among_other_text(self):
        self.assertEqual(review.parse('See [1] and [the page].\n[{"p": 0, "quote": "a ] b"}] done [x]'), [{"p": 0, "quote": "a ] b"}])
        for bad in ("nothing here", "[{\"p\": 0,"):
            with self.assertRaises(ValueError):
                review.parse(bad)

    def test_one_odd_item_does_not_lose_the_others(self):
        raw = ["text", None, {"p": 0, "quote": 5, "cat": "ai_tone"},
               {"p": "0", "quote": "leverage", "cat": "ai_tone", "sev": "high", "fix": "use"},
               {"p": 0, "quote": "synergy", "cat": "ai_tone", "sev": None}]
        items, rejected = review.validate(raw, "en", [PAR], ["ai_tone"], "r")
        self.assertEqual([(i["quote"], i["sev"]) for i in items], [("leverage", 3), ("synergy", 1)])
        self.assertEqual(len(rejected), 3)

    def test_code_is_neither_sent_nor_marked(self):
        pars = [PAR, "```\nleverage = 1\n```", "Last words."]
        prompt = review.build_prompt(review.templates()["de-ai"], "en", pars)
        self.assertNotIn("leverage = 1", prompt)
        self.assertIn("[2] Last words.", prompt)               # numbering still matches the page
        items, rejected = review.validate([{"p": 1, "quote": "leverage", "cat": "ai_tone"}], "en", pars, ["ai_tone"], "r")
        self.assertEqual((items, rejected[0]["reason"]), ([], "the quote is in a code block"))


class Agreement(unittest.TestCase):
    def pick(self, runs, pars=(PAR,), rule="strict"):
        pars = list(pars)
        return consensus.pick(consensus.clusters([{"agent": a, "items": i} for a, i in runs], pars), pars, rule)

    def test_one_model_saying_it_twice_is_one_vote(self):
        same = item("A", "leverage synergy", "use")
        picks, left = self.pick([("A", [same]), ("A", [same]), ("B", [item("B", "leverage synergy", "apply")])])
        self.assertEqual((picks, left["notSame"]), ([], 1))
        picks, _ = self.pick([("A", [same]), ("B", [item("B", "leverage synergy", "use")])])
        self.assertEqual((picks[0]["who"], picks[0]["votes"]), (["A", "B"], 2))

    def test_a_phrase_used_twice_is_left_for_the_author(self):
        picks, left = self.pick([(a, [item(a, "in order to", "to")]) for a in "AB"], ["In order: in order to win, in order to lose."])
        self.assertEqual((picks, left["ambiguous"]), ([], 1))


class Settings(unittest.TestCase):
    def test_tests_finishing_together_keep_every_result(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(models, "STATUS", Path(d) / "usage/t.json"), \
                mock.patch.object(files, "LOCKS", Path(d) / "locks"), mock.patch.object(acp, "ask_agent", return_value="ready"):
            ts = [threading.Thread(target=models.test, args=(f"m{i}",)) for i in range(12)]
            [t.start() for t in ts], [t.join() for t in ts]
            self.assertEqual(len(models.tests()), 12)

    def test_backups_made_in_the_same_second_are_all_kept(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(files, "LOCKS", Path(d) / "locks"):
            f = Path(d) / "agents.json"
            f.write_text(json.dumps({"a": {"cmd": ["x"]}, "b": {"cmd": ["y"]}}))
            for i in range(4):
                models.update("a", path=f, label=f"L{i}")
            self.assertEqual(len(list(Path(d).glob("agents.json.bak-*"))), 4)

    def test_codex_runs_without_its_shell(self):
        cmd = models.no_tools(["/usr/bin/codex", "exec", "-s", "read-only", "-m", "x"])
        self.assertEqual(cmd[:5], ["/usr/bin/codex", "exec", "--ignore-user-config", "-c", "features.shell_tool=false"])
        half = ["codex", "exec", "-c", "features.shell_tool=false", "-m", "x"]      # an earlier, partial setting
        self.assertIn("--ignore-user-config", models.no_tools(half))
        self.assertEqual(models.no_tools(cmd), cmd)
        self.assertEqual(models.no_tools(["claude", "exec"]), ["claude", "exec"])
        for a in acp.agents().values():
            if Path(a["cmd"][0]).name == "codex":
                self.assertIn("features.shell_tool=false", a["cmd"])

    def test_a_codex_answer_that_used_a_tool_is_refused(self):
        def events(*items):
            rows = [{"type": "item.completed", "item": i} for i in items] + [{"type": "turn.completed", "usage": {"output_tokens": 3}}]
            return "\n".join(json.dumps(r) for r in rows)
        usage = {}
        acp._parse_codex(events({"type": "reasoning"}, {"type": "agent_message", "text": "[]"}), usage)
        self.assertEqual(usage["tokens"]["output"], 3)
        for item in ({"type": "command_execution"}, {"type": "mcp_tool_call", "server": "node_repl", "tool": "js"}):
            with self.assertRaisesRegex(acp.ACPError, "used a tool"):
                acp._parse_codex(events(item, {"type": "agent_message", "text": "[]"}), {})

    def test_an_old_codex_says_what_to_do(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "codex"
            exe.write_text("#!/bin/sh\nexit 2\n")
            exe.chmod(0o755)
            with self.assertRaisesRegex(acp.ACPError, "update it"):
                acp.ask_print([str(exe), "exec"], "hi", timeout=10, output_file="-o", parse="codex-json")

    def test_a_model_id_cannot_be_an_option(self):
        with self.assertRaises(ValueError):
            models.entry("claude", "--dangerously-skip-permissions")


class Stopping(unittest.TestCase):
    # a launcher around the real process, as npm-installed CLIs are; the child writes its pid
    CMD = [sys.executable, "-c", "import subprocess,sys,time\nsys.stdin.read()\n"
           "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\nopen(sys.argv[1],'w').write(str(p.pid))\ntime.sleep(60)"]

    def test_cancel_ends_the_model_and_what_it_started(self):
        with tempfile.TemporaryDirectory() as d:
            pidfile, got = Path(d) / "pid", []

            def run():
                with acp.job("j1"):
                    def one(_):
                        try:
                            acp.ask_print([*self.CMD, str(pidfile)], "hi", timeout=50)
                        except Exception as e:  # noqa: BLE001
                            got.append(e)
                    t = threading.Thread(target=acp.carry_job(one), args=(0,))
                    t.start(), t.join()
            t0, t = time.time(), threading.Thread(target=run)
            t.start()
            while not (pidfile.exists() and pidfile.read_text()) and time.time() - t0 < 20:
                time.sleep(0.05)
            self.assertTrue(acp.cancel("j1"))
            t.join(10)
            self.assertFalse(t.is_alive())
            self.assertIsInstance(got[0], acp.Cancelled)
            pid = int(pidfile.read_text())
            for _ in range(50):
                if not alive(pid):
                    break
                time.sleep(0.05)
            self.assertFalse(alive(pid))
            self.assertFalse(acp.cancel("j1"))

    def test_an_acp_session_leaves_no_folder_behind(self):
        fake = ("import sys,json\nfor l in sys.stdin:\n m=json.loads(l); r={'initialize':{},'session/new':{'sessionId':'s'}}.get(m['method'],{'stopReason':'end_turn'})\n"
                " if m['method']=='session/prompt': print(json.dumps({'method':'session/update','params':{'update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'ready'}}}}))\n"
                " print(json.dumps({'id':m['id'],'result':r}),flush=True)")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(tempfile, "tempdir", d):
            self.assertEqual(acp.ask([sys.executable, "-c", fake], "hi", timeout=20), "ready")
            self.assertEqual(os.listdir(d), [])
            with self.assertRaises(acp.ACPError):
                acp.ask([sys.executable, "-c", "raise SystemExit(3)"], "hi", timeout=20)
            self.assertEqual(os.listdir(d), [])


def alive(pid):
    try:
        stat = Path(f"/proc/{pid}/stat")
        if stat.parent.parent.joinpath("self").exists():
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Page(unittest.TestCase):
    def test_text_cannot_close_the_data_element(self):
        data = {"doc": "x", "t": "</script><script>alert(1)</script><!--"}
        html = build.render(data)
        start = html.index('<script id="data"')
        blob = html[html.index(">", start) + 1:html.index("</script>", start)]
        self.assertEqual(json.loads(blob), data)


if __name__ == "__main__":
    unittest.main()
