"""CLI project-path validation: a bad positional must fail, not create directories."""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from contextpilot.cli import main


class ProjectPathValidationTests(unittest.TestCase):
    def _run(self, cwd: Path, *argv: str) -> tuple[int, str]:
        err = io.StringIO()
        previous = Path.cwd()
        os.chdir(cwd)
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = main(list(argv))
        finally:
            os.chdir(previous)
        return code, err.getvalue()

    def test_missing_path_is_rejected_without_creating_it(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for command in ("symbols", "index", "status", "bootstrap"):
                with self.subTest(command=command):
                    code, err = self._run(root, command, "not_a_project")
                    self.assertEqual(code, 2)
                    self.assertIn("Project directory not found", err)
                    self.assertFalse((root / "not_a_project").exists())

    def test_file_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "notes.txt").write_text("x", encoding="utf-8")
            code, err = self._run(root, "symbols", "notes.txt")
            self.assertEqual(code, 2)
            self.assertIn("Not a directory", err)


if __name__ == "__main__":
    unittest.main()
