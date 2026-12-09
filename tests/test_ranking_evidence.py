"""Ranking evidence: marked code, undeclared symbols, full-file term search."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from contextpilot.ranking import _identifiers, rank_files


def _repo(files: dict[str, str]) -> tempfile.TemporaryDirectory:
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(git + ["init", "-q"], cwd=root, check=True)
    subprocess.run(git + ["add", "."], cwd=root, check=True)
    subprocess.run(git + ["commit", "-qm", "init"], cwd=root, check=True)
    return tmp


@unittest.skipUnless(shutil.which("git"), "requires git")
class RankingEvidenceTests(unittest.TestCase):
    def test_identifiers_from_code_spans_and_calls(self):
        names = _identifiers("Fix `copy` and `pickle` of `Sentinel`, `cli_runner.invoke` and Command.main()")
        for name in ("copy", "pickle", "Sentinel", "cli_runner", "invoke", "Command", "main"):
            self.assertIn(name, names)
        self.assertNotIn("Fix", names)

    def test_marked_class_ranks_its_definition_before_examples_and_tests(self):
        files = {"pkg/_utils.py": "class Sentinel:\n    pass\n",
                 "examples/demo.py": "from pkg._utils import Sentinel\nSentinel()\n",
                 "tests/test_utils.py": "from pkg._utils import Sentinel\n"}
        with _repo(files) as d:
            self.assertEqual(rank_files(Path(d), "Fix `copy` and `pickle` of `Sentinel` members", limit=3)[0],
                             "pkg/_utils.py")

    def test_undeclared_constant_points_at_source_that_uses_it(self):
        # Filenames that echo task words must not outrank the code using the symbol.
        files = {"pkg/_utils.py": "def proxies():\n    return env.get('NO_PROXY')\n",
                 "pkg/ipv6.py": "def support():\n    pass\n",
                 "pkg/localhost.py": "def support():\n    pass\n",
                 "tests/test_proxies.py": "NO_PROXY = 'x'\n",
                 "docs/advanced.md": "Set NO_PROXY to skip proxies.\n"}
        with _repo(files) as d:
            self.assertEqual(rank_files(Path(d), "NO_PROXY should support IPv6 and localhost", limit=3)[0],
                             "pkg/_utils.py")

    def test_common_words_are_not_limited_to_first_scanned_files(self):
        # Many early files mention one common word each; only the target holds
        # all task words. A filename echoing one word must not win on its own.
        files = {f"aaa/mod{i:02d}.py": "server = 1\n" * 3 for i in range(80)}
        files.update({f"bbb/mod{i:02d}.py": "name = 1\n" * 3 for i in range(80)})
        files["aaa/parsing.py"] = "x = 1\n"
        files["zz/app.py"] = "def parse_server_name(server, name):\n    # parsing\n    pass\n"
        with _repo(files) as d:
            self.assertEqual(rank_files(Path(d), "Fix server name parsing", limit=5)[0], "zz/app.py")


if __name__ == "__main__":
    unittest.main()
