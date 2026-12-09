import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextpilot.ranking import rank_files
from contextpilot.indexer import build_index, query_exact_symbols
from contextpilot.orchestrator import parse_usage, run_agent
from contextpilot.runview import claude_total_tokens, agent_message
from contextpilot.benchmark import _reset


class HardeningTests(unittest.TestCase):
    def test_partial_usage(self):
        events = "\n".join(json.dumps({"type":"turn.completed","usage":u}) for u in
                           [{"input_tokens":100,"output_tokens":10},{"input_tokens":200}])
        self.assertEqual(parse_usage("codex",events),{})
        self.assertIsNone(agent_message(events)["total_tokens"])
        self.assertIsNone(claude_total_tokens({"modelUsage":{"main":{}}}))

    def test_symbol_definition_before_noise(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for i in range(90):
                (root/f"noise{i}.py").write_text("# parse_usage token accounting\n",encoding="utf-8")
            (root/"runner.py").write_text("def parse_usage(): pass\n",encoding="utf-8")
            subprocess.run(["git","init","-q"],cwd=root,check=True)
            subprocess.run(["git","add","."],cwd=root,check=True)
            self.assertEqual(rank_files(root,"Fix parse_usage token accounting",limit=1),["runner.py"])
            build_index(root)
            self.assertIn(("runner.py","parse_usage"),query_exact_symbols(root,["parse_usage"]))
            (root/"runner.py").write_text("def other(): pass # edited\n",encoding="utf-8")
            self.assertNotIn(("runner.py","parse_usage"),query_exact_symbols(root,["parse_usage"]))

    def test_reset_pinned_revision_and_ignored_state(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            def git(*args):
                return subprocess.run(["git","-c","user.name=Test","-c","user.email=test@example.invalid",*args],cwd=root,check=True,capture_output=True,text=True).stdout.strip()
            git("init","-q")
            (root/".gitignore").write_text("scratch/\n")
            (root/"a.py").write_text("original")
            git("add",".");git("commit","-qm","initial")
            revision=git("rev-parse","HEAD")
            (root/"scratch").mkdir();(root/"scratch"/"cache").write_text("old")
            (root/"a.py").write_text("changed")
            git("add",".");git("commit","-qm","agent")
            _reset(root,revision)
            self.assertEqual(git("rev-parse","HEAD"),revision)
            self.assertFalse((root/"scratch").exists())
            self.assertEqual((root/"a.py").read_text(),"original")

    def test_denial_not_success(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            raw=json.dumps({"type":"result","result":"denied","permission_denials":[{"tool_name":"Edit"}],
                            "usage":{"input_tokens":50,"output_tokens":5}})
            with patch("contextpilot.orchestrator.build_bundle",return_value="bundle"), \
                 patch("contextpilot.orchestrator.shutil.which",return_value="claude"), \
                 patch("contextpilot.orchestrator.is_git_repo",return_value=True), \
                 patch("contextpilot.orchestrator.run",return_value=subprocess.CompletedProcess([],0,stdout="")), \
                 patch("contextpilot.orchestrator.subprocess.run",return_value=subprocess.CompletedProcess([],0,stdout=raw)):
                self.assertEqual(run_agent(root,"Change app.py","claude",True,False),1)
