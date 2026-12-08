import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from contextpilot.runview import (agent_message, create_launcher, git_changes, launcher_script, log_level,
                                  parse_run_output, project_state)

CLAUDE = json.dumps({"type": "result", "is_error": False, "result": "Renamed the title.", "num_turns": 7,
                     "usage": {"input_tokens": 5, "output_tokens": 5},
                     "modelUsage": {"main": {"inputTokens": 10, "outputTokens": 20, "cacheReadInputTokens": 300,
                                             "cacheCreationInputTokens": 40},
                                    "subagent": {"inputTokens": 1, "outputTokens": 2}},
                     "permission_denials": [
                         {"tool_name": "Edit", "tool_input": {"file_path": "a.txt"}}]})
TELEMETRY = {"run_id": "r1", "agent": "claude", "agent_exit_code": 0, "checks": [], "checks_requested": True}


class RunViewTests(unittest.TestCase):
    def test_claude_output(self):
        text = (CLAUDE + "\n\n" + json.dumps(TELEMETRY, indent=2) + "\n"
                + "[ERROR] No complete successful automated check set; inspect results.\n")
        parsed = parse_run_output(text)
        self.assertEqual(parsed["agent_text"], "Renamed the title.")
        self.assertEqual(parsed["total_tokens"], 373)  # all models incl. subagents, not just `usage`
        self.assertEqual(parsed["num_turns"], 7)
        self.assertNotIn("cost_usd", parsed)
        self.assertEqual(parsed["denials"][0]["tool"], "Edit")
        self.assertEqual(parsed["telemetry"]["run_id"], "r1")
        self.assertEqual(len(parsed["errors"]), 0)  # trailing log lines after telemetry are not body

    def test_errors_review_and_ansi(self):
        review = json.dumps({"type": "result", "result": "Looks fine."})
        text = ("\x1b[31m[ERROR]\x1b[0m Execution requires a Git repository with an initial commit.\n"
                "[WARN ] careful\n" + CLAUDE + "\n\nSpecialist review (qa):\n" + review + "\n"
                + json.dumps(TELEMETRY, indent=2))
        parsed = parse_run_output(text)
        self.assertEqual(parsed["errors"], ["Execution requires a Git repository with an initial commit."])
        self.assertEqual(parsed["warnings"], ["careful"])
        self.assertEqual(parsed["review_role"], "qa")
        self.assertEqual(parsed["review_text"], "Looks fine.")
        self.assertEqual(log_level("[ OK  ] created"), "ok")
        self.assertIsNone(log_level("plain"))

    def test_codex_output(self):
        lines = "\n".join(json.dumps(e) for e in (
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Done."}},
            {"type": "turn.completed", "usage": {"input_tokens": 1, "cached_input_tokens": 1, "output_tokens": 2}}))
        self.assertEqual(agent_message(lines)["text"], "Done.")
        self.assertEqual(agent_message(lines)["total_tokens"], 3)
        self.assertEqual(agent_message(lines)["num_turns"], 1)
        self.assertFalse(agent_message("not json")["parsed"])

    def test_git_changes_and_state(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # Don't let a git repository in a parent folder (e.g. a dotfiles repo in $HOME) leak in.
            previous = os.environ.get("GIT_CEILING_DIRECTORIES")
            os.environ["GIT_CEILING_DIRECTORIES"] = str(root.resolve().parent)
            self.addCleanup(lambda: os.environ.pop("GIT_CEILING_DIRECTORIES", None) if previous is None
                            else os.environ.__setitem__("GIT_CEILING_DIRECTORIES", previous))
            self.assertEqual(project_state(root)["git"], "none")
            run = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)
            run("init", "-q")
            run("config", "user.email", "t@example.com")
            run("config", "user.name", "t")
            (root / "a.txt").write_text("one\n", encoding="utf-8")
            self.assertEqual(project_state(root)["git"], "no-commits")
            run("add", "a.txt")
            run("commit", "-qm", "init")
            self.assertEqual(project_state(root)["git"], "clean")
            (root / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
            (root / "b.txt").write_text("new\n", encoding="utf-8")
            (root / ".ai-context").mkdir()
            (root / ".ai-context" / "x.md").write_text("generated\n", encoding="utf-8")
            changes = {c["path"]: c for c in git_changes(root)}
            self.assertEqual(set(changes), {"a.txt", "b.txt"})
            self.assertEqual(changes["a.txt"]["added"], "1")
            self.assertTrue(changes["b.txt"]["untracked"])
            self.assertEqual(project_state(root)["changed"], 2)

    def test_markdown_chunks_and_html(self):
        from contextpilot.desktop import TABLE, markdown_chunks
        from contextpilot.runview import markdown_to_html, report_html
        md = ("## Title\n- item with `code` and **bold**\n---\n```\nraw\n```\n"
              "| File | State |\n|---|---|\n| `a.py` | ok |\n\nShould I fix it?")
        chunks = markdown_chunks(md)
        tags = {text: tags for text, tags in chunks}
        self.assertIn("mdh", tags["Title\n"])
        self.assertIn("code", tags["code"])
        self.assertIn("strong", tags["bold"])
        self.assertIn("codeblock", tags["raw\n"])
        self.assertEqual(tags[TABLE], (["File", "State"], [["`a.py`", "ok"]]))
        page = markdown_to_html(md + "\n<script>x</script>")
        self.assertIn("<h3>Title</h3>", page)
        self.assertIn("<td><code>a.py</code></td>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", report_html({"task": "<b>t</b>", "summary": md}))

    def test_session_ids(self):
        claude = json.dumps({"type": "result", "result": "ok", "session_id": "s-1"})
        self.assertEqual(agent_message(claude)["session_id"], "s-1")
        codex = json.dumps({"type": "thread.started", "thread_id": "t-9"})
        self.assertEqual(agent_message(codex)["session_id"], "t-9")

    def test_launcher(self):
        script = launcher_script(Path("C:/Py/pythonw.exe"))
        self.assertIn("-m contextpilot.desktop", script)
        with tempfile.TemporaryDirectory() as d:
            path = create_launcher(Path(d))
            self.assertTrue(path.is_file())
            self.assertIn("contextpilot.desktop", path.read_text(encoding="utf-8"))
            if os.name == "nt":
                self.assertEqual(path.name, "ContextPilot.bat")
