"""Antigravity reviewer coverage. The stub uses stdio ACP, so no account or quota is needed."""
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from prose_quorum import acp, models, review

STUB = r"""
import json, os, sys
from pathlib import Path

assert sys.argv[1:] == ["acp", "--stdio", "--sandbox", "--disable-telemetry", "--include-default-customizations=false"]
assert all(k not in os.environ for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"))

def emit(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

model = os.environ.get("TEST_MODEL", "gemini-helium")
effort = os.environ.get("TEST_EFFORT")
discovery = os.environ.get("TEST_DISCOVERY")
steps = ["initialize", "session/new"]
if not discovery:
    steps += ["session/set_mode", "session/set_config_option"]
    if effort:
        steps += ["session/set_config_option"]
    steps += ["session/prompt"]
for method in steps:
    raw = sys.stdin.readline()
    if not raw:
        break
    req = json.loads(raw)
    if os.environ.get("TEST_TRACE"):
        with open(os.environ["TEST_TRACE"], "a") as f:
            f.write(req.get("method", "response") + "\n")
    assert req.get("method") == method, req
    params = req.get("params", {})
    result = {}
    if method == "initialize":
        assert params["clientCapabilities"] == {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
    if method == "session/new":
        assert Path(params["cwd"]).name.startswith("lens-agy-")
        assert not list(Path.cwd().iterdir())
        assert params["mcpServers"] == []
        result = {"sessionId": "test",
                  "models": {"availableModels": [{"modelId": "gemini-helium-high", "name": "Helium (High)"},
                                                  {"modelId": "claude-sonnet-5-5-medium", "name": "Sonnet (Medium)"},
                                                  {"modelId": "not-configurable", "name": "Unavailable"}]},
                  "configOptions": [{"id": "model-picker", "category": "model", "options": [
                      {"name": "Models", "options": [{"value": "gemini-helium", "name": "Helium"},
                                                   {"value": "claude-sonnet-5-5", "name": "Sonnet"}]}]}]}
        if discovery:
            emit(id=req["id"], result=result)
            assert not sys.stdin.readline(), "discovery sent an unexpected request"
            break
    if method == "session/set_mode":
        assert params == {"sessionId": "test", "modeId": "plan"}
    if method == "session/set_config_option":
        kind = params["configId"]
        assert params == {"sessionId": "test", "configId": kind, "value": model if kind == "model-picker" else effort}
        if os.environ.get("TEST_WRONG_MODEL"):
            emit(id=req["id"], result={"configOptions": [{"id": "model-picker", "category": "model",
                                                         "currentValue": "gemini-4-neon"}]})
            assert not sys.stdin.readline(), "prompt sent after wrong model"
            break
        final_effort = effort if kind == "effort-picker" and not os.environ.get("TEST_WRONG_EFFORT") else "high"
        result = {"configOptions": [{"id": "model-picker", "category": "model", "currentValue": model},
                                    {"id": "effort-picker", "category": "thought_level", "currentValue": final_effort,
                                     "options": [{"value": "high"}, {"value": "medium"}]}]}
        if kind == "effort-picker" and os.environ.get("TEST_WRONG_EFFORT"):
            emit(id=req["id"], result=result)
            assert not sys.stdin.readline(), "prompt sent after wrong effort"
            break
    if method == "session/prompt":
        assert "test draft" in params["prompt"][0]["text"]
        emit(id=42, method="session/request_permission", params={"options": [
            {"kind": "allow_once", "optionId": "allow"}, {"kind": "reject_once", "optionId": "deny"}]})
        assert json.loads(sys.stdin.readline())["result"]["outcome"]["optionId"] == "deny"
        emit(method="session/update", params={"update": {"sessionUpdate": "agent_message_chunk",
             "content": {"type": "text", "text": "[]"}}})
        result = {"stopReason": "end_turn", "usage": {"inputTokens": 4, "outputTokens": 2}}
        emit(id=req["id"], result=result)
        break
    emit(id=req["id"], result=result)
"""


class Antigravity(unittest.TestCase):
    def test_registered_source_and_model_updates(self):
        cfg = models.validate(models.load())
        entry = cfg["antigravity-helium"]
        self.assertEqual(entry, models.entry("antigravity-cli", "gemini-helium", entry["label"]))
        self.assertEqual(models.runner_of(entry), "antigravity-cli")
        self.assertNotIn("antigravity-helium", models.panel(cfg))
        self.assertNotEqual(models.default_id(cfg), "antigravity-helium")
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "agents.json"
            config.write_text(json.dumps(cfg))
            models.update("antigravity-helium", path=config, model="gemini-4-neon")
            changed = models.load(config)["antigravity-helium"]
            self.assertEqual(changed["model"], "gemini-4-neon")
            self.assertEqual(changed["cmd"], models.ANTIGRAVITY)

    def test_review_uses_qualified_model_and_denies_permission(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "agy"
            exe.write_text(f"#!{sys.executable}\n" + textwrap.dedent(STUB))
            exe.chmod(0o755)
            log = Path(d) / "agent.log"
            with patch("prose_quorum.clipath.which", return_value=str(exe)), \
                 patch("prose_quorum.usage.record") as record, \
                 patch.dict(os.environ, {"GEMINI_API_KEY": "unused", "GOOGLE_API_KEY": "unused",
                                         "GOOGLE_APPLICATION_CREDENTIALS": "unused"}):
                result = acp.ask_agent("antigravity-helium", "test draft", cwd=d, timeout=5, log=log)
                self.assertEqual(review.parse(result), [], log.read_text())
                self.assertEqual(record.call_args.kwargs["tokens"]["output"], 2)
                trace = Path(d) / "trace"
                with patch.dict(os.environ, {"TEST_WRONG_MODEL": "1", "TEST_TRACE": str(trace)}), \
                     self.assertRaisesRegex(acp.ACPError, "did not confirm model"):
                    acp.ask_agent("antigravity-helium", "test draft", timeout=5)
                self.assertEqual(trace.read_text().splitlines(),
                                 ["initialize", "session/new", "session/set_mode", "session/set_config_option"])


    def test_account_catalog_and_effort_variant(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "agy"
            exe.write_text(f"#!{sys.executable}\n" + textwrap.dedent(STUB))
            exe.chmod(0o755)
            with patch("prose_quorum.clipath.which", return_value=str(exe)):
                trace = Path(d) / "trace"
                with patch.dict(os.environ, {"TEST_DISCOVERY": "1", "TEST_TRACE": str(trace)}):
                    ids = {m["id"] for m in models.available("antigravity-cli")}
                self.assertEqual(trace.read_text().splitlines(), ["initialize", "session/new"])
                self.assertEqual(ids, {"gemini-helium", "gemini-helium-high", "claude-sonnet-5-5",
                                       "claude-sonnet-5-5-medium"})
                with patch.dict(os.environ, {"TEST_MODEL": "claude-sonnet-5-5", "TEST_EFFORT": "medium"}):
                    with tempfile.TemporaryDirectory(prefix="lens-agy-") as cwd:
                        reply = acp.ask(models.ANTIGRAVITY, "test draft", cwd=cwd, session_mode="plan",
                                        session_model="claude-sonnet-5-5-medium", timeout=5)
                        self.assertEqual(reply, "[]")
                        trace.write_text("")
                        with patch.dict(os.environ, {"TEST_TRACE": str(trace)}), \
                             self.assertRaisesRegex(acp.ACPError, "not available"):
                            acp.ask(models.ANTIGRAVITY, "test draft", cwd=cwd, session_mode="plan",
                                    session_model="claude-sonnet-5-5-high", timeout=5)
                        self.assertEqual(trace.read_text().splitlines(), ["initialize", "session/new", "session/set_mode"])
                        trace.write_text("")
                        with patch.dict(os.environ, {"TEST_TRACE": str(trace), "TEST_WRONG_EFFORT": "1"}), \
                             self.assertRaisesRegex(acp.ACPError, "did not confirm model"):
                            acp.ask(models.ANTIGRAVITY, "test draft", cwd=cwd, session_mode="plan",
                                    session_model="claude-sonnet-5-5-medium", timeout=5)
                        self.assertEqual(trace.read_text().splitlines(), ["initialize", "session/new", "session/set_mode",
                                                                        "session/set_config_option", "session/set_config_option"])

    def test_antigravity_reviews_require_a_model(self):
        with self.assertRaisesRegex(ValueError, "needs a model id"):
            models.entry("antigravity-cli")
        entry = {"cmd": models.ANTIGRAVITY, "secrets": [], "mode": "acp", "billing": "subscription"}
        with patch("prose_quorum.acp.agents", return_value={"agy": entry}), \
             patch("prose_quorum.acp.ask") as ask, \
             patch("prose_quorum.usage.record"):
            with self.assertRaisesRegex(acp.ACPError, "needs an explicit model"):
                acp.ask_agent("agy", "test draft")
            ask.assert_not_called()
