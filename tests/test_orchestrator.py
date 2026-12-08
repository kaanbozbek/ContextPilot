import unittest
from contextpilot.orchestrator import agent_command, parse_usage

class AgentTests(unittest.TestCase):
    def test_codex(self):
        self.assertEqual(agent_command("codex", "codex")[-1], "-")
        self.assertIn("workspace-write", agent_command("codex", "codex"))
        usage = parse_usage("codex", '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":60,"output_tokens":20}}')
        self.assertEqual(usage["cached_input_tokens"], 60)

    def test_claude(self):
        self.assertIn("default", agent_command("claude", "claude"))
        self.assertEqual(parse_usage("claude", '{"usage":{"input_tokens":10,"output_tokens":5}}')["output_tokens"], 5)
        self.assertEqual(parse_usage("claude", "not json"), {})
