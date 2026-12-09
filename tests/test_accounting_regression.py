import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.orchestrator import parse_usage, run_agent
from contextpilot.runview import agent_message, claude_total_tokens
from contextpilot.usage_budget import TokenBudget


class AccountingRegressionTests(unittest.TestCase):
    def test_partial_codex_turn_invalidates_entire_call(self):
        raw = "\n".join(json.dumps({"type": "turn.completed", "usage": u}) for u in [
            {"input_tokens": 100, "output_tokens": 10}, {"input_tokens": 200}])
        self.assertEqual(parse_usage("codex", raw), {})
        self.assertIsNone(agent_message(raw)["total_tokens"])

    def test_invalid_claude_model_usage_is_unknown(self):
        self.assertIsNone(claude_total_tokens({"modelUsage": {"main": {}}}))
        self.assertIsNone(claude_total_tokens({"modelUsage": {"main": {"inputTokens": 5, "outputTokens": -1}}}))

    def test_all_model_usage_shared_by_runner_and_parser(self):
        event = {"type": "result", "result": "done", "usage": {"input_tokens": 5, "output_tokens": 5},
                 "modelUsage": {"main": {"inputTokens": 10, "outputTokens": 20, "cacheReadInputTokens": 300},
                                "sub": {"inputTokens": 1, "outputTokens": 2}}}
        raw = json.dumps(event)
        budget = TokenBudget("claude", 300)
        budget.record("initial", parse_usage("claude", raw), agent_message(raw)["total_tokens"])
        self.assertEqual(budget.known, 333)
        self.assertEqual(budget.state(), "exceeded")

    def test_denial_never_returns_success(self):
        event = {"type": "result", "result": "could not edit", "session_id": "s",
                 "permission_denials": [{"tool_name": "Edit"}],
                 "usage": {"input_tokens": 50, "output_tokens": 5}}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with patch("contextpilot.orchestrator.build_bundle", return_value="bundle"), \
                 patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
                 patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([], 0, stdout="")), \
                 patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
                 patch("contextpilot.orchestrator.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(event))):
                self.assertEqual(run_agent(root, "Change app.py", "claude", True, False), 1)
            data = json.loads((root / ".ai-context" / "agent-usage.jsonl").read_text())
            self.assertEqual(data["runner_exit_code"], 1)
            self.assertEqual(data["permission_denials"], ["Edit"])
