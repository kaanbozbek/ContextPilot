import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.indexer import build_index
from contextpilot.ranking import rank_files, _index_symbols
from contextpilot.bundle import build_bundle
from contextpilot.common import should_ignore_path
from contextpilot.tokens import estimate_tokens


class RetrievalRegressionTests(unittest.TestCase):
    def test_exact_identifiers_beat_noise(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "README.md").write_text("parse usage context expansion " * 300)
            (root / "orchestrator.py").write_text("def parse_usage(): pass\n")
            (root / "expansion.py").write_text("def expand_context(): pass\n")
            (root / "mcp_server.py").write_text("def contextpilot_expand_context(): pass\n")
            (root / ".git").write_text("gitdir: /invalid")
            self.assertEqual(rank_files(root, "Fix parse_usage so incomplete counters fail", 3)[0],
                             "orchestrator.py")
            ranked = rank_files(root, "Explain expand_context and contextpilot_expand_context pagination", 8)
            self.assertTrue({"expansion.py", "mcp_server.py"} <= set(ranked))
            self.assertNotIn(".git", ranked)
            self.assertTrue(should_ignore_path(".git"))

    def test_sqlite_lookup_validates_freshness_and_private_symbols(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / "worker.py"
            p.write_text("def _reset(): pass\n")
            build_index(root)
            self.assertEqual(_index_symbols(root, ["_reset"]), ["worker.py"])
            p.write_text("def other_function(): pass\n")
            self.assertEqual(_index_symbols(root, ["_reset"]), [])
            self.assertNotIn("worker.py", rank_files(root, "Fix _reset", 3))

    def test_explicit_path_before_lexical_results(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "src").mkdir()
            (root / "src" / "target.py").write_text("x = 1\n")
            (root / "noise.py").write_text("target " * 100)
            self.assertEqual(rank_files(root, "Change src/target.py", 1), ["src/target.py"])

    def test_bundle_keeps_task_and_small_scope(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "app.py").write_text('message = "Nothing here"\n')
            task = 'Change the empty-state message "Nothing here"'
            b = build_bundle(root, task, "auto")
            self.assertIn(task, b)
            self.assertIn("app.py", b)
            self.assertLessEqual(estimate_tokens(b), 300)
            self.assertNotIn("## Timestamp", b)
