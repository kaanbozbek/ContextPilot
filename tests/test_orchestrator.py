import unittest
from contextpilot.orchestrator import agent_command, parse_usage

class AgentTests(unittest.TestCase):
    def test_codex(self):
        self.assertEqual(agent_command("codex", "codex")[-1], "-")
        self.assertIn("workspace-write", agent_command("codex", "codex"))
        usage = parse_usage("codex", '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":60,"output_tokens":20}}')
        self.assertEqual(usage["cached_input_tokens"], 60)

    def test_claude(self):
        cmd = agent_command("claude", "claude")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")
        self.assertNotIn("--resume", cmd)
        resumed = agent_command("claude", "claude", "abc")
        self.assertEqual(resumed[resumed.index("--resume") + 1], "abc")
        self.assertEqual(agent_command("codex", "codex", "t1")[-3:], ["resume", "t1", "-"])
        self.assertEqual(parse_usage("claude", '{"usage":{"input_tokens":10,"output_tokens":5}}')["output_tokens"], 5)
        self.assertEqual(parse_usage("claude", "not json"), {})
