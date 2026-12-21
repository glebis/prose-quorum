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

steps = ["initialize", "session/new", "session/set_mode", "session/set_config_option", "session/prompt", None]
for method in steps:
    req = json.loads(sys.stdin.readline())
    assert req.get("method") == method, req
    params = req.get("params", {})
    result = {}
    if method == "initialize":
        assert params["clientCapabilities"] == {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
    if method == "session/new":
        assert Path(params["cwd"]).name.startswith("lens-agy-")
        assert not list(Path.cwd().iterdir())
        assert params["mcpServers"] == []
        result = {"sessionId": "test"}
    if method == "session/set_mode":
        assert params == {"sessionId": "test", "modeId": "plan"}
    if method == "session/set_config_option":
        assert params == {"sessionId": "test", "configId": "model", "value": "gemini-helium"}
        if os.environ.get("TEST_WRONG_MODEL"):
            emit(id=req["id"], result={"configOptions": [{"id": "model", "currentValue": "gemini-4-neon"}]})
            assert not sys.stdin.readline(), "prompt sent after wrong model"
            break
        result = {"configOptions": [{"id": "model", "currentValue": "gemini-helium"}]}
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
                with patch.dict(os.environ, {"TEST_WRONG_MODEL": "1"}), \
                     self.assertRaisesRegex(acp.ACPError, "did not confirm model"):
                    acp.ask_agent("antigravity-helium", "test draft", timeout=5)
