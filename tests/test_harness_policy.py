import tempfile
import unittest
from pathlib import Path

from contextpilot import content
from contextpilot.common import OPTS, write_agent_policy


class HarnessPolicyTests(unittest.TestCase):
    def test_policy_is_optional(self):
        for policy in (content.AGENTS_MD_BLOCK, content.CLAUDE_MD_BLOCK,
                       content.CONTEXTPILOT_AGENTS_BLOCK, content.CONTEXTPILOT_CLAUDE_BLOCK,
                       content.CONTEXTPILOT_COPILOT_INSTRUCTIONS_MD,
                       content.CONTEXTPILOT_CLAUDE_SKILL_MD,
                       content.CONTEXTPILOT_ANTIGRAVITY_SKILL_MD):
            self.assertIn("native tools directly", policy)
            self.assertNotIn("For each new task", policy)
            self.assertNotIn("First Reads", policy)

    def test_consolidates_and_preserves_user_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "AGENTS.md"
            path.write_text("# User rules\nUse pnpm.\n"
                            "<!-- ctxp:begin:agent-context-policy -->\nold\n"
                            "<!-- ctxp:end:agent-context-policy -->\n"
                            "Keep this.\n"
                            "<!-- BEGIN CONTEXTPILOT MANAGED SECTION -->\nold2\n"
                            "<!-- END CONTEXTPILOT MANAGED SECTION -->\n", encoding="utf-8")
            write_agent_policy(path, "agent-context-policy", content.AGENTS_MD_BLOCK)
            result = path.read_text(encoding="utf-8")
            self.assertEqual(result.count("BEGIN CONTEXTPILOT MANAGED SECTION"), 1)
            self.assertNotIn("ctxp:begin:", result)
            self.assertIn("Use pnpm.", result)
            self.assertIn("Keep this.", result)
            write_agent_policy(path, "agent-context-policy", content.AGENTS_MD_BLOCK)
            self.assertEqual(path.read_text(encoding="utf-8"), result)

    def test_dry_run_preserves_legacy_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "CLAUDE.md"
            original = ("<!-- ai-context:begin:claude-code-instructions -->\nold\n"
                        "<!-- ai-context:end:claude-code-instructions -->\n")
            path.write_text(original, encoding="utf-8")
            previous = OPTS.dry_run
            try:
                OPTS.dry_run = True
                write_agent_policy(path, "claude-code-instructions", content.CLAUDE_MD_BLOCK)
                self.assertEqual(path.read_text(encoding="utf-8"), original)
            finally:
                OPTS.dry_run = previous


if __name__ == "__main__":
    unittest.main()
