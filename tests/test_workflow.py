import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.expansion import expand_context
from contextpilot.workflow import execute_workflow, validate_workflow, worktree_fingerprint


def spec():
    return {"id": "demo", "nodes": [
        {"id": "ui", "agent": "codex", "task": "UI", "depends_on": ["api"]},
        {"id": "api", "agent": "claude", "task": "API"},
    ]}


class WorkflowValidationTests(unittest.TestCase):
    def test_topological_order_and_preview(self):
        self.assertEqual([n["id"] for n in validate_workflow(spec())], ["api", "ui"])
        self.assertEqual(execute_workflow(Path("."), spec())[1]["agents"], ["claude", "codex"])

    def test_cycle_and_unknown_dependency(self):
        for dep in ("ui", "missing"):
            s = spec()
            s["nodes"][1]["depends_on"] = [dep]
            with self.assertRaises(ValueError):
                validate_workflow(s)

    def test_invalid_ids_and_types(self):
        for field, value in (("id", "../escape"), ("agent", "shell"), ("repair", True), ("check", "yes")):
            s = spec()
            s["nodes"][0][field] = value
            with self.assertRaises(ValueError):
                validate_workflow(s)

    def test_expansion_is_bounded_read_only_and_excludes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(8):
                (root / f"file{i}.py").write_text("needle = 1\n", encoding="utf-8")
            with patch("contextpilot.search.command_exists", return_value=False):
                first = expand_context(root, "needle", limit=3)
                second = expand_context(root, "needle", offset=first["next_offset"], limit=3)
                excluded = expand_context(root, "needle", exclude=[first["locations"][0]["path"]])
            self.assertEqual(len(first["locations"]), 3)
            self.assertTrue(set(x["path"] for x in first["locations"]).isdisjoint(x["path"] for x in second["locations"]))
            self.assertNotIn(first["locations"][0]["path"], [x["path"] for x in excluded["locations"]])
            self.assertFalse((root / ".ai-context").exists())
            self.assertNotIn("needle = 1", json.dumps(first))
            with self.assertRaises(ValueError):
                expand_context(root, "needle", path_filter="..")


@unittest.skipUnless(shutil.which("git"), "Git required")
class WorkflowExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for args in (["init"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Test"]):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)
        (self.root / "app.py").write_text("initial\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.root, check=True, capture_output=True)
        self.calls = []

    def runner(self, root, task, agent, execute, check, **kw):
        self.calls.append((agent, kw["token_budget"]))
        (root / "app.py").write_text(str(self.calls), encoding="utf-8")
        kw["_record_callback"]({"run_id": str(len(self.calls)), "token_budget": {"known_tokens": 20, "complete": True}})
        return 0

    def test_multi_agent_checkpoint_and_resume_skip(self):
        s = spec()
        s["token_budget"] = 100
        code, state = execute_workflow(self.root, s, True, runner=self.runner)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [("claude", 100), ("codex", 80)])
        self.assertEqual(state["known_tokens"], 40)
        self.assertEqual(execute_workflow(self.root, s, True, True, runner=self.runner)[0], 0)
        self.assertEqual(len(self.calls), 2)
        (self.root / "app.py").write_text("external edit", encoding="utf-8")
        with self.assertRaises(ValueError):
            execute_workflow(self.root, s, True, True, runner=self.runner)

    def test_budget_blocks_dependent_node(self):
        s = spec()
        s["token_budget"] = 20
        code, state = execute_workflow(self.root, s, True, runner=self.runner)
        self.assertEqual(code, 1)
        self.assertEqual(state["status"], "budget_blocked")
        self.assertEqual(len(self.calls), 1)

    def test_failure_blocks_dependents_and_requires_retry(self):
        def fail(*args, **kw):
            return 1
        s = spec()
        self.assertEqual(execute_workflow(self.root, s, True, runner=fail)[0], 1)
        with self.assertRaises(ValueError):
            execute_workflow(self.root, s, True, True, runner=self.runner)
        self.assertEqual(execute_workflow(self.root, s, True, True, True, runner=self.runner)[0], 0)

    def test_untracked_fingerprint_changes(self):
        before = worktree_fingerprint(self.root)
        (self.root / "new.txt").write_text("a", encoding="utf-8")
        after = worktree_fingerprint(self.root)
        self.assertNotEqual(before, after)
        (self.root / "new.txt").write_text("b", encoding="utf-8")
        self.assertNotEqual(after, worktree_fingerprint(self.root))


if __name__ == "__main__":
    unittest.main()
