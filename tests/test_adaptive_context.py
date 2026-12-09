import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.adaptive import context_budget, fit_sections
from contextpilot.bundle import build_bundle
from contextpilot.ranking import rank_files
from contextpilot.search import SearchMatch, SearchResult
from contextpilot.tokens import estimate_tokens


class AdaptiveContextTests(unittest.TestCase):
    def test_complexity_routing(self):
        self.assertEqual(context_budget('Change the empty-state message "Nothing here"').mode, "fast")
        self.assertEqual(context_budget("Buton rengini değiştir").mode, "fast")
        self.assertEqual(context_budget("Explain the score calculation").mode, "standard")
        self.assertEqual(context_budget("Refactor authentication across all services").mode, "deep")
        self.assertEqual(context_budget("Buton rengini her yerde değiştir").mode, "deep")
        self.assertLess(context_budget("Fix a typo").max_files,
                        context_budget("Refactor the architecture").max_files)

    def test_sections_respect_target_without_cutting_entries(self):
        required = "Original task\n"
        output = fit_sections(required, [("Files", ["- small.py", "x" * 5000])], 100)
        self.assertIn("small.py", output)
        self.assertNotIn("x" * 5000, output)
        self.assertLessEqual(estimate_tokens(output), 100)

    def test_long_task_is_not_truncated(self):
        required = "original " * 1000
        output = fit_sections(required, [("Files", ["optional.py"])], 100)
        self.assertTrue(output.startswith(required))
        self.assertIn("exceeds", output)
        self.assertNotIn("optional.py", output)

    def test_literal_ranked_ahead_of_general_match(self):
        def search(root, query, limit=60):
            path = "exact.py" if query == "Nothing here" else "general.py"
            return SearchResult(query=query, matches=[SearchMatch(path, 1, query)])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "exact.py").write_text("Nothing here")
            (root / "general.py").write_text("other")
            with patch("contextpilot.ranking.smart_search", side_effect=search):
                self.assertEqual(rank_files(root, 'Change message "Nothing here"', limit=1), ["exact.py"])

    def test_filename_evidence_survives_text_match_cap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "storage.py").write_text("def persist(): pass\n", encoding="utf-8")
            (root / "metrics.py").write_text("def measure(): pass\n", encoding="utf-8")
            for i in range(30):
                (root / f"noise{i}.py").write_text("# storage metrics\n", encoding="utf-8")
            def search(root, query, limit=60):
                return SearchResult(query=query, matches=[
                    SearchMatch(f"noise{i}.py", 1, query) for i in range(30)])
            with patch("contextpilot.ranking.smart_search", side_effect=search):
                ranked = rank_files(root, "Refactor storage and metrics", limit=3)
            self.assertTrue({"storage.py", "metrics.py"} <= set(ranked))

    def test_fast_bundle_uses_small_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for i in range(8):
                (root / f"file{i}.py").touch()
            task = 'Change the empty-state message "Nothing here"'
            with patch("contextpilot.ranking.rank_files", return_value=[f"file{i}.py" for i in range(8)]) as rank:
                bundle = build_bundle(root, task, "auto")
            rank.assert_called_once_with(root, task, limit=3)
            self.assertIn(task, bundle)
            self.assertIn("file0.py", bundle)
            self.assertNotIn("file3.py", bundle)
            self.assertLessEqual(estimate_tokens(bundle), context_budget(task).target_tokens)
            self.assertNotIn("Relevant Symbols", bundle)


if __name__ == "__main__":
    unittest.main()
