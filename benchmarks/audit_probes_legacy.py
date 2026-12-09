"""Diagnostic probes for the pinned merged release, not product fixes.

PASS here means the probe executed and observed the specified behavior;
a reproduced defect is NOT a product pass. No model or paid API is invoked.

The observation probe imports ContextPilot from a detached worktree at BASE
(in a subprocess with that snapshot's ``src`` first on ``PYTHONPATH``), so it
keeps reproducing the pinned release's defects after later fixes removed or
changed the probed helpers (for example ``benchmark._reset``).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from contextpilot.adaptive import context_budget
from contextpilot.bundle import build_bundle
from contextpilot.tokens import estimate_tokens

BASE = "cc96c40799b4dea57e3e15a2588895fb783d6e2a"
CHECKOUT = Path(__file__).resolve().parents[1]


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=Audit", "-c", "user.email=audit@example.invalid",
                           *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8")


def _has_base():
    if not shutil.which("git"):
        return False
    return subprocess.run(["git", "cat-file", "-e", BASE + "^{commit}"], cwd=CHECKOUT,
                          capture_output=True).returncode == 0


# Runs inside the BASE snapshot; prints one AUDIT_OBSERVATIONS JSON line.
_PROBE = r'''
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import contextpilot
from contextpilot.benchmark import _reset, strip_contextpilot
from contextpilot.orchestrator import parse_usage, run_agent
from contextpilot.runview import claude_total_tokens
from contextpilot.tokens import summarize_benchmark

snapshot_src = Path(sys.argv[1]).resolve()
loaded_from = Path(contextpilot.__file__).resolve()
assert snapshot_src in loaded_from.parents, f"probe loaded {loaded_from}, not the BASE snapshot"


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=Audit", "-c", "user.email=audit@example.invalid",
                           *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8")


def init_repo(root):
    git(root, "init", "-q")
    (root / ".gitignore").write_text("scratch/\n", encoding="utf-8")
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")


def row(arm, tokens, rep=1, code=0, agent="claude", benchmark="b"):
    return {"task_id": "same", "arm": arm, "total_tokens": tokens, "exit_code": code,
            "rep": rep, "agent": agent, "benchmark_id": benchmark}


observations = {}
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    init_repo(root)
    (root / "scratch").mkdir()
    (root / "scratch" / "cache").write_text("prior run", encoding="utf-8")
    _reset(root)
    observations["ignored_state_survives_reset"] = (root / "scratch" / "cache").exists()
    initial = git(root, "rev-parse", "HEAD").stdout.strip()
    (root / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "unexpected agent commit")
    _reset(root)
    observations["agent_commit_survives_reset"] = git(root, "rev-parse", "HEAD").stdout.strip() != initial

observations["failed_pair_survivorship"] = summarize_benchmark([
    row("plain", 100, 1), row("ctxp", 80, 1),
    row("plain", 100, 2), row("ctxp", 9999, 2, code=1),
])["saving_pct"]
observations["different_models_and_runs_mixed"] = summarize_benchmark([
    row("plain", 100, agent="claude", benchmark="first"),
    row("ctxp", 10, agent="codex", benchmark="second"),
])["saving_pct"]
try:
    summarize_benchmark([row("plain", 0), row("ctxp", 1)])
    observations["zero_baseline_crashes"] = False
except ZeroDivisionError:
    observations["zero_baseline_crashes"] = True
instructions = "# Project\nUse pytest.\nContextPilot is optional.\n"
observations["plain_arm_loses_unrelated_instructions"] = "Use pytest." not in strip_contextpilot(instructions)
events = "\n".join(json.dumps(e) for e in [
    {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10}},
    {"type": "turn.completed", "usage": {"input_tokens": 200}},
])
observations["partial_codex_usage_reported_as_aggregate"] = parse_usage("codex", events)
observations["malformed_claude_usage_reported_as_zero"] = claude_total_tokens({"modelUsage": {"main": {}}})

with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    init_repo(root)
    message = {"type": "result", "result": "I could not edit the file.", "session_id": "s",
               "permission_denials": [{"tool_name": "Edit", "tool_input": {}}],
               "usage": {"input_tokens": 50, "output_tokens": 5}}
    with patch("contextpilot.orchestrator.build_bundle", return_value="bundle"), \
         patch("contextpilot.orchestrator.shutil.which", return_value="claude"), \
         patch("contextpilot.orchestrator.run", return_value=subprocess.CompletedProcess([], 0, stdout="")), \
         patch("contextpilot.orchestrator.is_git_repo", return_value=True), \
         patch("contextpilot.orchestrator.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(message))):
        observations["denied_run_exit_code"] = run_agent(root, "Change app.py", "claude", True, False)
    observations["denied_run_file_unchanged"] = (root / "app.py").read_text(encoding="utf-8") == "x = 1\n"

print("AUDIT_OBSERVATIONS " + json.dumps(observations, sort_keys=True), flush=True)
'''


@unittest.skipUnless(_has_base(), "requires Git and the pinned BASE commit (fetch full history)")
class AuditProbes(unittest.TestCase):
    def test_audit_observations(self):
        with tempfile.TemporaryDirectory() as d:
            tree = Path(d) / "snapshot"
            git(CHECKOUT, "worktree", "add", "--detach", str(tree), BASE)
            try:
                snapshot_src = tree / "src"
                env = {**os.environ, "PYTHONPATH": os.pathsep.join(
                    [str(snapshot_src), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep)}
                with tempfile.TemporaryDirectory() as work:
                    result = subprocess.run([sys.executable, "-c", _PROBE, str(snapshot_src)], cwd=work,
                                            env=env, capture_output=True, text=True, encoding="utf-8",
                                            timeout=300)
            finally:
                git(CHECKOUT, "worktree", "remove", "--force", str(tree))
        self.assertEqual(result.returncode, 0, result.stderr)
        line = next((l for l in result.stdout.splitlines() if l.startswith("AUDIT_OBSERVATIONS ")), None)
        self.assertIsNotNone(line, result.stdout)
        print(line, flush=True)
        observations = json.loads(line.split(" ", 1)[1])

        self.assertTrue(observations["ignored_state_survives_reset"])
        self.assertTrue(observations["agent_commit_survives_reset"])
        self.assertEqual(observations["failed_pair_survivorship"], 20.0)
        self.assertEqual(observations["different_models_and_runs_mixed"], 90.0)
        self.assertTrue(observations["zero_baseline_crashes"])
        self.assertTrue(observations["plain_arm_loses_unrelated_instructions"])
        self.assertEqual(observations["partial_codex_usage_reported_as_aggregate"], {"input_tokens": 300, "output_tokens": 10})
        self.assertEqual(observations["malformed_claude_usage_reported_as_zero"], 0)
        self.assertEqual(observations["denied_run_exit_code"], 0)
        self.assertTrue(observations["denied_run_file_unchanged"])

    def test_real_maintenance_task_retrieval(self):
        # Real issues against the unmodified product snapshot. The baseline
        # is a targeted literal git grep, not an LLM. The task-specific query
        # terms are present in the task text and fixed before execution.
        cases = [
            ("zero-tokens", "Fix summarize_benchmark so zero-token baseline runs cannot crash the report.",
             ["summarize_benchmark"], ["src/contextpilot/tokens.py"]),
            ("dirty-reset", "Fix _reset so ignored files left by a prior benchmark run do not contaminate later repetitions.",
             ["_reset"], ["src/contextpilot/benchmark.py"]),
            ("denied-edit", "Make run_agent report failure when permission_denials are present and the agent exits zero.",
             ["run_agent", "permission_denials"], ["src/contextpilot/orchestrator.py", "src/contextpilot/runview.py"]),
            ("partial-usage", "Reject incomplete Codex counters in parse_usage instead of aggregating partial usage.",
             ["parse_usage"], ["src/contextpilot/orchestrator.py"]),
            ("checkpoint", "Review worktree_fingerprint and execute_workflow for resumable execution after an interruption.",
             ["worktree_fingerprint", "execute_workflow"], ["src/contextpilot/workflow.py"]),
            ("cross-provider", "Refactor token_total and claude_total_tokens to share consistent provider accounting.",
             ["token_total", "claude_total_tokens"], ["src/contextpilot/usage_budget.py", "src/contextpilot/runview.py"]),
            ("safety", "Review scan_text_for_secrets and exact_matches before sending source snippets to the agent.",
             ["scan_text_for_secrets", "exact_matches"], ["src/contextpilot/secrets.py", "src/contextpilot/bundle.py"]),
            ("expansion", "Explain expand_context and contextpilot_expand_context pagination.",
             ["expand_context", "contextpilot_expand_context"], ["src/contextpilot/expansion.py", "src/contextpilot/mcp_server.py"]),
        ]
        checkout = CHECKOUT
        results = []
        with tempfile.TemporaryDirectory() as d:
            tree = Path(d) / "snapshot"
            git(checkout, "worktree", "add", "--detach", str(tree), BASE)
            try:
                for ident, task, terms, expected in cases:
                    cap = context_budget(task).max_files
                    plain_times, ctxp_times = [], []
                    plain, assisted, bundle = [], [], ""
                    for trial in range(3):
                        for arm in (("plain", "ctxp") if trial % 2 == 0 else ("ctxp", "plain")):
                            start = time.perf_counter()
                            if arm == "plain":
                                args = ["git", "grep", "-l", "-I", "-i", "-F"]
                                for term in terms:
                                    args += ["-e", term]
                                p = subprocess.run(args + ["--", "."], cwd=tree, capture_output=True,
                                                   text=True, encoding="utf-8", check=True)
                                plain = p.stdout.splitlines()[:cap]
                                plain_times.append((time.perf_counter() - start) * 1000)
                            else:
                                bundle = build_bundle(tree, task, "auto")
                                m = re.search(r"^## Likely Relevant Files\n(.*?)(?=^## |\Z)", bundle, re.M | re.S)
                                assisted = re.findall(r"^- \x60([^\x60\n]+)\x60", m.group(1), re.M) if m else []
                                ctxp_times.append((time.perf_counter() - start) * 1000)
                    results.append({"task": ident, "cap": cap, "expected": expected,
                                    "plain_hits": len(set(expected) & set(plain)),
                                    "ctxp_hits": len(set(expected) & set(assisted)),
                                    "plain_files": plain, "ctxp_files": assisted,
                                    "plain_ms": round(statistics.median(plain_times), 3),
                                    "ctxp_ms": round(statistics.median(ctxp_times), 3),
                                    "plain_paths_est_tokens": estimate_tokens("\n".join(plain)),
                                    "ctxp_bundle_est_tokens": estimate_tokens(bundle)})
            finally:
                git(checkout, "worktree", "remove", "--force", str(tree))
        print("AUDIT_RETRIEVAL " + json.dumps(results, ensure_ascii=False), flush=True)
        self.assertEqual(len(results), 8)


if __name__ == "__main__":
    unittest.main()
