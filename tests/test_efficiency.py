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
            # The exact match is the file's line anchor; it is not repeated below.
            self.assertIn("`app.py` L1: TITLE = 'Old Lab'", bundle)
            self.assertEqual(bundle.count("TITLE = 'Old Lab'"), 1)
            self.assertNotIn("Recommended First Reads", bundle)
            self.assertLess(len(bundle), 3000)

    def test_summarize_benchmark(self):
        from contextpilot.tokens import benchmark_quality
        def row(arm, value, rep, **kwargs):
            return dict(schema_version=2, benchmark_id="b", source_commit="abc",
                        agent="claude", model="pinned", cli_version="1", expected_tasks=1,
                        expected_reps=2, task_id="t", task="fix bug", verifier_sha256="hash",
                        verifier_exit_code=0, quality_status="passed", exit_code=0,
                        arm=arm, total_tokens=value, rep=rep, **kwargs)
        rows = [row("plain", 100, 1), row("ctxp", 80, 1),
                row("plain", 300, 2), row("ctxp", 220, 2)]
        self.assertEqual(summarize_benchmark(rows)["saving_pct"], 25.0)
        bad = [dict(r) for r in rows]
        bad[-1].update(exit_code=1, quality_status="failed", total_tokens=9999)
        self.assertIsNone(summarize_benchmark(bad))
        self.assertEqual(benchmark_quality(bad)["ctxp"]["known_tokens_including_failures"], 10079)
        for mutation in ({"agent": "codex"}, {"benchmark_id": "other"},
                         {"model": "different"}, {"total_tokens": 0},
                         {"verifier_sha256": None}, {"quality_status": "unverified"},
                         {"total_tokens": None}, {"rep": 1}):
            bad = [dict(r) for r in rows]
            bad[-1].update(mutation)
            self.assertIsNone(summarize_benchmark(bad), mutation)
        self.assertIsNone(summarize_benchmark(rows[:-1]))
        self.assertIsNone(summarize_benchmark([]))

    def test_strip_contextpilot(self):
        text = "# Project\nUse pnpm.\n\n# ContextPilot Instructions\nRun ctxp bundle.\n## Tests\nnpm test\n"
        self.assertEqual(strip_contextpilot(text), "# Project\nUse pnpm.\n\n## Tests\nnpm test")
        self.assertEqual(strip_contextpilot("# ContextPilot\nctxp only\n"), "")

    def test_mixed_instructions_are_preserved(self):
        text = "# Project\nUse pytest.\nContextPilot is optional.\n"
        self.assertEqual(strip_contextpilot(text), text.strip())

    def test_fresh_clones_do_not_inherit_state_or_commits(self):
        from contextpilot.benchmark import _fresh_clone, _git, _verify
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "source"
            root.mkdir()
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                                            cwd=root, check=True, capture_output=True)
            git("init", "-q")
            (root / ".gitignore").write_text("scratch/\n")
            (root / "app.py").write_text("x = 1\n")
            git("add", ".")
            git("commit", "-qm", "original")
            sha = _git(root, "rev-parse", "HEAD").strip()
            a, b = Path(d) / "a", Path(d) / "b"
            _fresh_clone(root, a, sha)
            (a / "scratch").mkdir()
            (a / "scratch" / "state").write_text("dirty")
            (a / "app.py").write_text("x = 2\n")
            _git(a, "add", "app.py")
            _git(a, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "unexpected")
            self.assertEqual(_fresh_clone(root, b, sha), sha)
            self.assertFalse((b / "scratch").exists())
            self.assertEqual((b / "app.py").read_text(), "x = 1\n")
            self.assertEqual(_git(b, "remote").strip(), "")
            oracle = Path(d) / "oracle.py"
            oracle.write_text("import sys\nfrom pathlib import Path\nsys.exit(0 if (Path(sys.argv[1]) / 'app.py').read_text().strip() == 'x = 2' else 1)\n")
            self.assertEqual(_verify(a, oracle)["quality_status"], "passed")
            self.assertEqual(_verify(b, oracle)["quality_status"], "failed")

    def test_modified_verifier_is_not_executed(self):
        import hashlib
        from contextpilot.benchmark import _verify
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            script = root / "oracle.py"
            script.write_text("raise SystemExit(0)\n", encoding="utf-8")
            digest = hashlib.sha256(script.read_bytes()).hexdigest()
            self.assertEqual(_verify(root, script, digest)["quality_status"], "passed")
            script.write_text("from pathlib import Path\nPath('executed').touch()\n", encoding="utf-8")
            self.assertEqual(_verify(root, script, digest)["quality_status"], "error")
            self.assertFalse((root / "executed").exists())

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
