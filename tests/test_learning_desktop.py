import json
import tempfile
import unittest
from pathlib import Path
from contextpilot.learning import approve_feedback, relevant_feedback, summarize_usage
from contextpilot.specialists import select_specialist, reviewer_command
from contextpilot.desktop import project_root, cli_command

class LearningDesktopTests(unittest.TestCase):
    def test_feedback_explicit_and_retrieval(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder = root / ".ai-context"
            folder.mkdir()
            (folder / "agent-usage.jsonl").write_text(json.dumps({"run_id":"one"}) + "\n", encoding="utf-8")
            self.assertEqual(relevant_feedback(root, "dashboard"), [])
            with self.assertRaises(ValueError):
                approve_feedback(root, "missing", "dashboard", True)
            approve_feedback(root, "one", "dashboard: keep navigation unchanged", True)
            self.assertEqual(len(relevant_feedback(root, "dashboard")), 1)
            self.assertEqual(relevant_feedback(root, "database"), [])
            self.assertEqual(summarize_usage(root)["accepted_count"], 1)
            approve_feedback(root, "one", "dashboard: preserve the existing filter", False)
            self.assertEqual(summarize_usage(root)["rejected_count"], 1)
            self.assertEqual(summarize_usage(root)["accepted_count"], 0)

    def test_specialist_limits(self):
        self.assertIsNone(select_specialist("Buton rengini değiştir"))
        self.assertEqual(select_specialist("Sertifika güvenlik kontrolü"), "security")
        self.assertEqual(select_specialist("Database migration"), "architecture")
        self.assertIn("read-only", reviewer_command("codex", "codex"))
        self.assertIn("plan", reviewer_command("claude", "claude"))

    def test_project_path_and_cli(self):
        with tempfile.TemporaryDirectory(prefix="Context Pilot ") as d:
            root = Path(d).resolve()
            with self.assertRaises(ValueError):
                project_root(str(root))
            (root / "package.json").write_text("{}", encoding="utf-8")
            self.assertEqual(project_root(str(root)), root)
        self.assertEqual(cli_command("doctor")[-1], "doctor")
