import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contextpilot.router import route_context
from contextpilot.orchestrator import run_agent
from contextpilot.adaptive import context_budget


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("def parse_usage(): pass\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)

    def test_explicit_path_bypasses(self):
        route = route_context(self.root, "Change src/app.py")
        self.assertEqual(route.mode, "bypass")
        self.assertEqual(route.verified_targets, ("src/app.py",))
        self.assertEqual(route_context(self.root, "Change src/missing.py").mode, "light")

    def test_unique_symbol_and_duplicate(self):
        self.assertEqual(route_context(self.root, "Fix parse_usage").mode, "bypass")
        (self.root / "other.py").write_text("def parse_usage(): pass\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        self.assertEqual(route_context(self.root, "Fix parse_usage").mode, "light")

    def test_scope_and_override(self):
        self.assertEqual(route_context(self.root, "Refactor parse_usage across all services").mode, "deep")
        self.assertEqual(route_context(self.root, "Fix authentication").mode, "deep")
        self.assertEqual(route_context(self.root, "Fix the dashboard values").mode, "light")
        self.assertEqual(route_context(self.root, "Fix parse_usage", "deep").mode, "deep")
        self.assertEqual(context_budget("Fix typo", "deep").max_files, 16)

    def test_bypass_skips_bundle_and_keeps_telemetry(self):
        raw = json.dumps({"type":"result", "result":"done", "session_id":"s",
                          "usage":{"input_tokens":10,"output_tokens":2}})
        with patch("contextpilot.orchestrator.build_bundle") as build, \
             patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
             patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
             patch("contextpilot.orchestrator.changed_paths", return_value=[]), \
             patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([],0,stdout="")), \
             patch("contextpilot.orchestrator.subprocess.run", return_value=subprocess.CompletedProcess([],0,stdout=raw)) as launch:
            self.assertEqual(run_agent(self.root,"Change src/app.py","claude",True,False,context_mode="bypass"),0)
            self.assertNotIn("ContextPilot Bundle", launch.call_args.kwargs["input"])
        build.assert_not_called()
        record=json.loads((self.root/".ai-context"/"agent-usage.jsonl").read_text())
        self.assertEqual(record["context_route"]["selected"],"bypass")
        self.assertEqual(record["context_route"]["bundle_estimated_tokens"],0)
        self.assertEqual(record["total_tokens"],12)


if __name__=="__main__":
    unittest.main()
