import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from contextpilot.benchmark import _diff, _save_artifacts, _write_index, strip_contextpilot
from contextpilot.bundle import build_bundle, exact_matches, exact_terms
from contextpilot.tokens import summarize_benchmark


class EfficiencyTests(unittest.TestCase):
    def test_exact_terms(self):
        terms = exact_terms("Rename the product's name from 'Old Lab' to \"New Ledger\"; fix calculateScore in "
                            "src/score.ts. How is the reliability score calculated?")
        self.assertIn("Old Lab", terms)
        self.assertIn("New Ledger", terms)
        self.assertIn("calculateScore", terms)
        self.assertIn("src/score.ts", terms)
        self.assertIn("reliability_score", terms)
        self.assertFalse(any(t.startswith("s ") for t in terms))  # an apostrophe is not a quote

    def test_bundle_leads_with_exact_matches(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            previous = os.environ.get("GIT_CEILING_DIRECTORIES")
            os.environ["GIT_CEILING_DIRECTORIES"] = str(root.resolve().parent)
            self.addCleanup(lambda: os.environ.pop("GIT_CEILING_DIRECTORIES", None) if previous is None
                            else os.environ.__setitem__("GIT_CEILING_DIRECTORIES", previous))
            (root / "app.py").write_text("TITLE = 'Old Lab'\n", encoding="utf-8")
            (root / "CLAUDE.md").write_text("Old Lab instructions\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "-A"], cwd=root, check=True)
            self.assertEqual(exact_matches(root, "Rename 'Old Lab'"), [("app.py", 1, "TITLE = 'Old Lab'")])
            bundle = build_bundle(root, "Rename 'Old Lab' to 'New'", "auto")
            self.assertIn("`app.py:1`", bundle)
            self.assertNotIn("Recommended First Reads", bundle)
            self.assertLess(len(bundle), 3000)

    def test_summarize_benchmark(self):
        def row(arm, tokens, rep, accepted=True, agent="claude"):
            return dict(task_id="t", arm=arm, total_tokens=tokens, rep=rep, accepted=accepted,
                        agent=agent, revision="sha", benchmark_id="b", exit_code=0 if accepted else 1)
        rows = [row("plain", 100, 1), row("ctxp", 80, 1)]
        self.assertEqual(summarize_benchmark(rows)["saving_pct"], 20.0)
        rows += [row("plain", 100, 2), row("ctxp", 9999, 2, False)]
        result = summarize_benchmark(rows)
        self.assertIsNone(result["saving_pct"])
        self.assertEqual(result["tasks"][0]["ctxp_success"], 1)
        self.assertIsNone(summarize_benchmark([row("plain", 100, 1), row("ctxp", 10, 1, agent="codex")]))
        self.assertIsNone(summarize_benchmark([row("plain", 0, 1), row("ctxp", 1, 1)]))

    def test_strip_contextpilot(self):
        text = "# Project\nUse pnpm. ContextPilot optional.\n<!-- ctxp:begin:test -->\nManaged\n<!-- ctxp:end:test -->\n## Tests\nnpm test\n"
        self.assertEqual(strip_contextpilot(text), "# Project\nUse pnpm. ContextPilot optional.\n## Tests\nnpm test")

    def test_benchmark_artifacts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            previous = os.environ.get("GIT_CEILING_DIRECTORIES")
            os.environ["GIT_CEILING_DIRECTORIES"] = str(root.resolve().parent)
            self.addCleanup(lambda: os.environ.pop("GIT_CEILING_DIRECTORIES", None) if previous is None
                            else os.environ.__setitem__("GIT_CEILING_DIRECTORIES", previous))
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                                            cwd=root, check=True, capture_output=True)
            (root / "a.txt").write_text("old\n", encoding="utf-8")
            git("init", "-q")
            git("add", "-A")
            git("commit", "-qm", "init")
            (root / "a.txt").write_text("new\n", encoding="utf-8")
            (root / "b.txt").write_text("added\n", encoding="utf-8")
            diff = _diff(root)
            self.assertIn("+new", diff)
            self.assertIn("+added", diff)  # untracked files are part of the diff
            runs = root / "runs"
            row = {"arm": "ctxp", "rep": 1, "task_id": "t", "task": "Task", "total_tokens": 1200, "num_turns": 3,
                   "changed_files": ["a.txt", "b.txt"], **_save_artifacts(runs / "t_ctxp_r1", "Done.", diff)}
            _write_index(runs, [row])
            self.assertEqual((runs / "t_ctxp_r1.md").read_text(encoding="utf-8"), "Done.")
            self.assertIn("+added", (runs / "t_ctxp_r1.diff").read_text(encoding="utf-8"))
            index = (runs / "index.md").read_text(encoding="utf-8")
            self.assertIn("| ctxp | 1 | 1,200 | 3 | a.txt, b.txt | [report](t_ctxp_r1.md) | [diff](t_ctxp_r1.diff) |",
                          index)


if __name__ == "__main__":
    unittest.main()
