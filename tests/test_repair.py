import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.orchestrator import run_agent
from contextpilot.repair import (check_state, combine_usage, failure_signature,
                                 repair_prompt, stop_reason)


FAILED = [{"command": "pytest", "status": "failed", "exit_code": 1, "diagnostic_hash": "abc"}]
PASSED = [{"command": "pytest", "status": "passed", "exit_code": 0}]
SESSION = {"session_id": "s1", "denials": [], "is_error": False}


def agent_result(text, session="s1", denials=None):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps({
        "type": "result", "result": text, "session_id": session,
        "permission_denials": denials or [], "usage": {"input_tokens": 10, "output_tokens": 5},
        "total_cost_usd": 0.1,
    }))


class RepairTests(unittest.TestCase):
    def test_stop_conditions(self):
        self.assertEqual(check_state([]), "no_checks")
        self.assertEqual(stop_reason(PASSED, 0, 2, SESSION, set()), "passed")
        self.assertEqual(stop_reason([{"status": "missing"}], 0, 2, SESSION, set()), "checks_blocked")
        self.assertEqual(stop_reason(FAILED, 0, 2, {**SESSION, "denials": ["x"]}, set()), "agent_blocked")
        self.assertEqual(stop_reason(FAILED, 0, 2, {}, set()), "no_session")
        self.assertEqual(stop_reason(FAILED, 2, 2, SESSION, set()), "retry_limit")
        self.assertEqual(stop_reason(FAILED, 1, 2, SESSION, {failure_signature(FAILED)}), "repeated_failure")
        self.assertIsNone(stop_reason(FAILED, 0, 2, SESSION, set()))

    def test_prompt_does_not_forward_raw_diagnostics(self):
        prompt = repair_prompt([{**FAILED[0], "diagnostic": "SECRET", "diagnostic_hash": "abc"}])
        self.assertIn("pytest", prompt)
        self.assertNotIn("SECRET", prompt)
        self.assertNotIn("diagnostic_hash", prompt)

    def test_usage_aggregation(self):
        self.assertEqual(combine_usage([{"input_tokens": 10}, {"input_tokens": 20, "output_tokens": 4}]),
                         {"input_tokens": 30, "output_tokens": 4})

    def test_invalid_repair_is_rejected_without_agent(self):
        with patch("contextpilot.orchestrator.subprocess.run") as launch:
            self.assertEqual(run_agent(Path("."), "task", "claude", False, False, repair=1), 2)
            self.assertEqual(run_agent(Path("."), "task", "claude", True, False, resume="s1", repair=1), 2)
            self.assertEqual(run_agent(Path("."), "task", "claude", True, False, repair=4), 2)
        launch.assert_not_called()

    def test_loop_resumes_and_preserves_check_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("contextpilot.orchestrator.build_bundle", return_value="bundle"), \
                 patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
                 patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([], 0)), \
                 patch("contextpilot.orchestrator.changed_paths", side_effect=[[], ["a.py"], ["b.py"]]), \
                 patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
                 patch("contextpilot.orchestrator.detected_checks", side_effect=[["pytest"], ["ruff check ."]]), \
                 patch("contextpilot.orchestrator.run_checks", side_effect=[FAILED, PASSED + [
                     {"command": "ruff check .", "status": "passed", "exit_code": 0}]]) as checks, \
                 patch("contextpilot.orchestrator.subprocess.run", side_effect=[
                     agent_result("initial"), agent_result("fixed")]) as launch:
                self.assertEqual(run_agent(root, "task", "claude", True, False, repair=2), 0)
            self.assertEqual(launch.call_count, 2)
            self.assertIn("--resume", launch.call_args_list[1].args[0])
            self.assertEqual(checks.call_args_list[1].kwargs["commands"], ["pytest", "ruff check ."])
            record = json.loads((root / ".ai-context" / "agent-usage.jsonl").read_text())
            self.assertEqual(record["repair"]["status"], "passed")
            self.assertEqual(record["repair"]["attempted"], 1)
            self.assertEqual(record["usage"]["input_tokens"], 20)
            self.assertNotIn("diagnostic_hash", json.dumps(record))

    def test_loop_stops_for_identical_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("contextpilot.orchestrator.build_bundle", return_value="bundle"), \
                 patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
                 patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([], 0)), \
                 patch("contextpilot.orchestrator.changed_paths", side_effect=[[], ["a.py"], ["a.py"]]), \
                 patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
                 patch("contextpilot.orchestrator.detected_checks", return_value=["pytest"]), \
                 patch("contextpilot.orchestrator.run_checks", return_value=FAILED), \
                 patch("contextpilot.orchestrator.subprocess.run", side_effect=[
                     agent_result("initial"), agent_result("attempted")]) as launch:
                self.assertEqual(run_agent(root, "task", "claude", True, False, repair=3), 1)
            self.assertEqual(launch.call_count, 2)
            record = json.loads((root / ".ai-context" / "agent-usage.jsonl").read_text())
            self.assertEqual(record["repair"]["status"], "repeated_failure")


if __name__ == "__main__":
    unittest.main()
