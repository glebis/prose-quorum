"""pipeline.clean / pipeline.evaluate (the MCP clean_text / evaluate_text tools), with fake reviewers.

No model is called: review.ask_agent is replaced by a function that answers per agent, and the document
store and usage log point at a temporary folder.

Run: python3 -m unittest tests.test_pipeline -v
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prose_quorum import docstore
from prose_quorum import pipeline
from prose_quorum import review
from prose_quorum import usage as U

TEXT = ("We leverage synergy to empower teams across the whole company.\n\n"
        "Plain sentences stay as they are, because nobody flags them at all.\n\n"
        "It is not just a tool, but a journey of growth and learning.\n")


def fake_answers(spec):
    """spec: {agent: [ {p, quote, fix, cat?} ]} -> an ask_agent replacement that also logs a priced call."""
    def ask(agent_id, prompt, purpose="other", **kw):
        U.record(agent_id, "fake", purpose, 0.1, "api", tokens={"input": 10, "output": 10}, cost=0.30)
        items = [{"cat": "ai_tone", "sev": 2, "why": "stock phrase", **it} for it in spec.get(agent_id, [])]
        return "```json\n" + json.dumps(items) + "\n```"
    return ask


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.patches = [mock.patch.object(docstore, "DOCS", t / "docs"),
                        mock.patch.object(U, "LOG", t / "usage.jsonl"),
                        mock.patch("prose_quorum.acp.agents", return_value={a: {"label": a, "billing": "api"} for a in "ABC"})]
        for p in self.patches:
            p.start()
        review.agents = lambda: {a: {"label": a, "billing": "api"} for a in "ABC"}

    def tearDown(self):
        for p in self.patches:
            p.stop()
        review.agents = __import__("prose_quorum.acp", fromlist=["agents"]).agents
        self.tmp.cleanup()

    def run_clean(self, spec, **kw):
        with mock.patch.object(review, "ask_agent", fake_answers(spec)):
            return pipeline.clean(TEXT, agents=["A", "B", "C"], **kw)

    def test_strict_applies_only_identical_fixes(self):
        same = {"p": 0, "quote": "leverage synergy to empower", "fix": "help"}
        r = self.run_clean({"A": [same, {"p": 2, "quote": "a journey of growth", "fix": "a way to grow"}],
                            "B": [same, {"p": 2, "quote": "a journey of growth", "fix": "a path"}], "C": []})
        self.assertNotIn("stopped", r)
        self.assertEqual(r["text"].splitlines()[0], "We help teams across the whole company.")
        self.assertIn("a journey of growth", r["text"])               # flagged by two, worded differently: left
        step = r["steps"][0]
        self.assertEqual(step["applied"], 1)
        self.assertEqual(step["left_for_author"]["notSame"], 1)
        self.assertEqual(step["changes"][0]["agreed_by"], ["A", "B"])
        self.assertTrue(any(f["quote"] == "a journey of growth" for f in step["open_findings"]))
        self.assertEqual(r["metrics"]["before"]["words"] - r["metrics"]["after"]["words"], 3)

    def test_history_is_what_the_browser_replays(self):
        same = {"p": 0, "quote": "leverage synergy to empower", "fix": "help"}
        r = self.run_clean({"A": [same], "B": [same]})
        events = [json.loads(l) for l in docstore.history_path(r["id"]).read_text().splitlines()]
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual((ev["type"], ev["source"], ev["p"], ev["n"]), ("edit", "auto", 0, 1))
        self.assertEqual(ev["rule"], "strict")
        self.assertTrue(ev["batch"].startswith("auto-"))
        self.assertEqual(docstore.current_text(r["id"]), r["text"])
        self.assertEqual(len(docstore.reviews_path(r["id"]).read_text().splitlines()), 3)   # one run per reviewer

    def test_agreed_preset_takes_differently_worded_fixes(self):
        r = self.run_clean({"A": [{"p": 2, "quote": "a journey of growth", "fix": "a way to grow"}],
                            "B": [{"p": 2, "quote": "a journey of growth", "fix": "a path"}]}, preset="agreed")
        self.assertEqual(r["steps"][0]["applied"], 1)
        self.assertNotIn("a journey of growth", r["text"])

    def test_cost_cap_stops_between_steps(self):
        same = {"p": 0, "quote": "leverage synergy to empower", "fix": "help"}
        r = self.run_clean({"A": [same], "B": [same]}, rounds=2, max_cost_usd=0.5)
        self.assertEqual(len(r["steps"]), 1)                          # three calls at $0.30 each pass the cap
        self.assertIn("cost cap", r["stopped"])
        self.assertAlmostEqual(r["cost"]["spent_usd"], 0.9, places=4)
        self.assertIn("We help teams", r["text"])                     # the finished step is kept

    def test_failed_reviewers_are_reported_not_fatal(self):
        def ask(agent_id, prompt, **kw):
            if agent_id == "C":
                raise RuntimeError("C is down")
            return fake_answers({a: [{"p": 0, "quote": "leverage synergy to empower", "fix": "help"}] for a in "AB"})(agent_id, prompt, **kw)
        with mock.patch.object(review, "ask_agent", ask):
            r = pipeline.clean(TEXT, agents=["A", "B", "C"])
        self.assertEqual(r["steps"][0]["reviewers_failed"][0]["agent"], "C")
        self.assertEqual(r["steps"][0]["applied"], 1)

    def test_bad_options_fail_before_any_call(self):
        with self.assertRaises(ValueError):
            pipeline.clean(TEXT, preset="nope")
        with self.assertRaises(ValueError):
            pipeline.clean(TEXT, agents=["A", "Z"])
        with self.assertRaises(ValueError):
            pipeline.clean(TEXT, steps=[{"op": "rewrite"}])
        self.assertFalse(docstore.DOCS.exists() and any(docstore.DOCS.iterdir()))

    def test_evaluate_quick_makes_no_calls_and_no_document(self):
        with mock.patch.object(review, "ask_agent", side_effect=AssertionError("no calls in quick mode")):
            r = pipeline.evaluate(TEXT)
        self.assertEqual(r["mode"], "quick")
        self.assertEqual(r["metrics"]["sentences"], 3)
        self.assertNotIn("id", r)

    def test_evaluate_full_ranks_agreed_findings_first(self):
        spec = {"A": [{"p": 1, "quote": "nobody flags them", "fix": "x"}, {"p": 0, "quote": "leverage synergy", "fix": "use"}],
                "B": [{"p": 0, "quote": "leverage synergy", "fix": "use"}], "C": [{"p": 0, "quote": "leverage synergy", "fix": "use"}]}
        with mock.patch.object(review, "ask_agent", fake_answers(spec)), \
             mock.patch("prose_quorum.shape.score_text", return_value={"pct": 40.0, "lo": 30.0, "hi": 50.0}), \
             mock.patch("prose_quorum.shape.diagnose_text", return_value={"flags": []}):
            r = pipeline.evaluate(TEXT, mode="full", agents=["A", "B", "C"])
        f = r["review"]["findings"]
        self.assertEqual((f[0]["quote"], f[0]["agreement"]), ("leverage synergy", "all"))
        self.assertEqual(f[-1]["agreement"], "single")
        self.assertEqual(r["shape"]["pct"], 40.0)
        self.assertEqual(docstore.current_text(r["id"]), TEXT)          # evaluation never edits


    def test_structure_edits_keep_paragraph_slots(self):
        flag = {"qid": "q", "value": "v", "question": "How does the page open?", "type": "choice", "ai": 0.8, "human": 0.2,
                "stable": True, "length_linked": False, "alternatives": []}
        sg = {"plan": "open with the example", "edits": [{"p": 3, "after": ""}, {"p": 1, "after": "It is a way to grow. We help teams."}],
              "needs": ""}
        with mock.patch("prose_quorum.shape.diagnose_text", return_value={"flags": [flag]}), \
             mock.patch("prose_quorum.shape.suggest_structural_edit", return_value=sg):
            r = pipeline.clean(TEXT, preset="structure")
        events = [json.loads(l) for l in docstore.history_path(r["id"]).read_text().splitlines()]
        self.assertEqual([(e["source"], e["p"]) for e in events], [("structure", 2), ("structure", 0)])
        self.assertEqual(r["text"], "It is a way to grow. We help teams.\n\nPlain sentences stay as they are, because nobody flags them at all.\n")
        self.assertEqual(r["steps"][0]["edits"][0]["plan"], "open with the example")


if __name__ == "__main__":
    unittest.main()
