"""Token economy: line anchors, targeted test commands, bypass location, MCP core set."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from contextpilot.bundle import build_bundle
from contextpilot.orchestrator import bypass_location
from contextpilot.ranking import declaration_anchor
from contextpilot.test_impact import targeted_test_commands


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


SOURCE = "import os\n\n\n\ndef helper():\n    pass\n\n\nclass Parser:\n    def parse_usage(self, raw):\n        return raw\n"


@unittest.skipUnless(shutil.which("git"), "requires git")
class TokenEconomyTests(unittest.TestCase):
    def test_declaration_anchor_reports_the_declaration_line(self):
        with _repo({"pkg/usage.py": SOURCE}) as d:
            self.assertEqual(declaration_anchor(Path(d), "pkg/usage.py", ["parse_usage"]),
                             (10, "def parse_usage(self, raw):"))
            self.assertEqual(declaration_anchor(Path(d), "pkg/usage.py", ["helper", "Parser"])[0], 5)
            self.assertIsNone(declaration_anchor(Path(d), "pkg/usage.py", ["missing"]))

    def test_targeted_tests_match_by_name_then_import_and_pick_the_runner(self):
        unittest_files = {"pkg/usage.py": SOURCE, "pkg/other.py": "x = 1\n",
                          "tests/test_usage.py": "import unittest\nfrom pkg.usage import Parser\n",
                          "tests/test_misc.py": "import unittest\nfrom pkg.other import x\n"}
        with _repo(unittest_files) as d:
            self.assertEqual(targeted_test_commands(Path(d), ["pkg/usage.py"]),
                             ["python -m unittest tests/test_usage.py"])
            # No test named after the module: fall back to tests importing it.
            self.assertEqual(targeted_test_commands(Path(d), ["pkg/other.py"]),
                             ["python -m unittest tests/test_misc.py"])
        with _repo({**unittest_files, "pytest.ini": "[pytest]\n"}) as d:
            self.assertEqual(targeted_test_commands(Path(d), ["pkg/usage.py"]),
                             ["python -m pytest -q tests/test_usage.py"])

    def test_bundle_lists_anchors_and_the_targeted_check(self):
        files = {"pkg/usage.py": SOURCE, "tests/test_usage.py": "import unittest\nfrom pkg.usage import Parser\n",
                 "README.md": "parse_usage is documented here\n"}
        with _repo(files) as d:
            bundle = build_bundle(Path(d), "Make parse_usage and Parser reject partial counts", "auto")
            self.assertIn("- `pkg/usage.py` L", bundle)
            self.assertIn("python -m unittest tests/test_usage.py", bundle)
            self.assertNotIn("`README.md` L", bundle)  # text hits do not anchor non-code files

    def test_bundle_is_identical_across_runs_for_common_literals(self):
        # A literal far past any line cap; identical bundles keep prompt caches warm.
        files = {f"pkg/m{i:03d}.py": "optional = 1\n" * 3 for i in range(150)}
        files["pkg/validators.py"] = "def optional(x):\n    return x\n"
        with _repo(files) as d:
            first = build_bundle(Path(d), "Fix `optional` validator for tuples", "auto")
            self.assertTrue(all(build_bundle(Path(d), "Fix `optional` validator for tuples", "auto") == first
                                for _ in range(3)))
            self.assertIn("- `pkg/validators.py` L1: def optional(x):", first)

    def test_bypass_location_names_target_line_and_check(self):
        files = {"pkg/usage.py": SOURCE, "tests/test_usage.py": "import unittest\nfrom pkg.usage import Parser\n"}
        with _repo(files) as d:
            text = bypass_location(Path(d), "Fix parse_usage for partial counts", ("pkg/usage.py",))
            self.assertIn("`pkg/usage.py` L10: def parse_usage(self, raw):", text)
            self.assertIn("python -m unittest tests/test_usage.py", text)
            self.assertEqual(bypass_location(Path(d), "anything", ()), "")


@unittest.skipUnless(importlib.util.find_spec("mcp"), "requires the mcp extra")
class McpToolSetTests(unittest.TestCase):
    def test_core_is_default_and_all_restores_every_tool(self):
        import asyncio
        from contextpilot.mcp_server import CORE_TOOLS, build_server
        core = {t.name for t in asyncio.run(build_server().list_tools())}
        every = {t.name for t in asyncio.run(build_server("all").list_tools())}
        self.assertEqual(core, set(CORE_TOOLS))
        self.assertTrue(core < every)
        with self.assertRaises(ValueError):
            build_server("bogus")


if __name__ == "__main__":
    unittest.main()
