import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.orchestrator import run_agent
from contextpilot.usage_budget import TokenBudget, token_total


class UsageBudgetTests(unittest.TestCase):
    def test_provider_cache_accounting(self):
        self.assertEqual(token_total("codex", {"input_tokens": 100, "cached_input_tokens": 60,
                                                "output_tokens": 20}), 120)
        self.assertEqual(token_total("claude", {"input_tokens": 100, "cache_creation_input_tokens": 40,
                                                 "cache_read_input_tokens": 60, "output_tokens": 20}), 220)

    def test_invalid_or_missing_counters(self):
        for usage in ({}, {"input_tokens": 10}, {"input_tokens": True, "output_tokens": 1},
                      {"input_tokens": -1, "output_tokens": 1},
                      {"input_tokens": 5, "output_tokens": 1, "cached_input_tokens": 6}):
            self.assertIsNone(token_total("codex", usage))

    def test_exact_limit_blocks_additional_call(self):
        b = TokenBudget("codex", 100)
        b.record("initial", {"input_tokens": 80, "output_tokens": 20})
        self.assertEqual(b.block_reason("repair"), "token_budget_exhausted")
        self.assertEqual(b.report()["remaining"], 0)

    def test_missing_usage_fails_closed_only_when_enabled(self):
        b = TokenBudget("claude", 100)
        b.record("initial", {})
        self.assertEqual(b.block_reason("review"), "token_budget_usage_unavailable")
        self.assertIsNone(b.report()["remaining"])
        off = TokenBudget("claude")
        off.record("initial", {})
        self.assertIsNone(off.block_reason("review"))

    def test_overshoot_is_visible(self):
        b = TokenBudget("codex", 100)
        b.record("initial", {"input_tokens": 50, "output_tokens": 10})
        self.assertIsNone(b.block_reason("repair"))
        b.record("repair", {"input_tokens": 50, "output_tokens": 10})
        self.assertEqual(b.report()["status"], "exceeded")
        self.assertEqual(b.report()["known_tokens"], 120)

    def test_runner_blocks_repair_after_initial_usage(self):
        failed = [{"command": "pytest", "status": "failed", "exit_code": 1}]
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            "type": "result", "result": "initial", "session_id": "s1",
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("contextpilot.orchestrator.build_bundle", return_value="bundle"), \
                 patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
                 patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([], 0)), \
                 patch("contextpilot.orchestrator.changed_paths", side_effect=[[], ["a.py"]]), \
                 patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
                 patch("contextpilot.orchestrator.detected_checks", return_value=["pytest"]), \
                 patch("contextpilot.orchestrator.run_checks", return_value=failed), \
                 patch("contextpilot.orchestrator.subprocess.run", return_value=result) as launch:
                self.assertEqual(run_agent(root, "task", "claude", True, False, repair=2, token_budget=100), 1)
            launch.assert_called_once()
            record = json.loads((root / ".ai-context" / "agent-usage.jsonl").read_text())
            self.assertEqual(record["repair"]["attempted"], 0)
            self.assertEqual(record["repair"]["status"], "token_budget_exceeded")
            self.assertEqual(record["token_budget"]["known_tokens"], 110)

    def test_runner_blocks_specialist_at_exact_budget(self):
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            "type": "result", "result": "initial", "session_id": "s1",
            "usage": {"input_tokens": 80, "output_tokens": 20},
        }))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("contextpilot.orchestrator.build_bundle", return_value="bundle"), \
                 patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
                 patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([], 0)), \
                 patch("contextpilot.orchestrator.changed_paths", side_effect=[[], ["a.py"]]), \
                 patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
                 patch("contextpilot.orchestrator.subprocess.run", return_value=result), \
                 patch("contextpilot.specialists.run_review") as reviewer:
                self.assertEqual(run_agent(root, "Refactor auth", "claude", True, False,
                                           review=True, token_budget=100), 1)
            reviewer.assert_not_called()
            record = json.loads((root / ".ai-context" / "agent-usage.jsonl").read_text())
            self.assertEqual(record["review"]["status"], "token_budget_exhausted")


if __name__ == "__main__":
    unittest.main()
