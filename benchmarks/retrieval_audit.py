"""Paired retrieval audit. No LLM calls, no claim about provider token use."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sqlite3
import subprocess
import sys
import tempfile
import time

CURRENT = Path(__file__).resolve().parents[1]
CASES = [
    ("audit", "zero-tokens", "Fix summarize_benchmark so zero-token baseline runs cannot crash the report.", ["src/contextpilot/tokens.py"]),
    ("audit", "dirty-reset", "Fix _reset so ignored files left by a prior benchmark run do not contaminate later repetitions.", ["src/contextpilot/benchmark.py"]),
    ("audit", "denied-edit", "Make run_agent report failure when permission_denials are present and the agent exits zero.", ["src/contextpilot/orchestrator.py", "src/contextpilot/runview.py"]),
    ("audit", "partial-usage", "Reject incomplete Codex counters in parse_usage instead of aggregating partial usage.", ["src/contextpilot/orchestrator.py"]),
    ("audit", "checkpoint", "Review worktree_fingerprint and execute_workflow for resumable execution after an interruption.", ["src/contextpilot/workflow.py"]),
    ("audit", "cross-provider", "Refactor token_total and claude_total_tokens to share consistent provider accounting.", ["src/contextpilot/usage_budget.py", "src/contextpilot/runview.py"]),
    ("audit", "safety", "Review scan_text_for_secrets and exact_matches before sending source snippets to the agent.", ["src/contextpilot/secrets.py", "src/contextpilot/bundle.py"]),
    ("audit", "expansion", "Explain expand_context and contextpilot_expand_context pagination.", ["src/contextpilot/expansion.py", "src/contextpilot/mcp_server.py"]),
    ("additional", "search-render", "Review render_search_results and smart_search for output truncation.", ["src/contextpilot/search.py"]),
    ("additional", "index-refresh", "Explain build_index and query_index_for_file when a tracked file changes.", ["src/contextpilot/indexer.py"]),
    ("additional", "repair-stop", "Review check_state and failure_signature for repeated failures.", ["src/contextpilot/repair.py"]),
    ("additional", "reviewer", "Explain select_specialist and reviewer_command.", ["src/contextpilot/specialists.py"]),
    ("additional", "test-commands", "Review detect_test_commands and classify_changed_files.", ["src/contextpilot/test_impact.py", "src/contextpilot/impact.py"]),
    ("additional", "natural-budget", "Where are the limits for fast standard and deep context budgets defined?", ["src/contextpilot/adaptive.py"]),
    ("additional", "natural-checks", "Which code chooses test commands after file changes?", ["src/contextpilot/test_impact.py", "src/contextpilot/orchestrator.py"]),
    ("additional", "natural-search", "Where is the project search restricted to the repository?", ["src/contextpilot/search.py"]),
]
WORKER = r"""
import json, re, sys, time
from pathlib import Path
from contextpilot.bundle import build_bundle
from contextpilot.tokens import estimate_tokens
root, task = Path(sys.argv[1]), sys.argv[2]
start = time.perf_counter()
bundle = build_bundle(root, task, "auto")
ms = (time.perf_counter() - start) * 1000
section = re.search(r"^## Likely Relevant Files\n(.*?)(?=^## |\Z)", bundle, re.M | re.S)
paths = re.findall(r"^- \x60([^\x60\n]+)\x60", section.group(1), re.M) if section else []
print(json.dumps({"paths": paths, "estimated_tokens": estimate_tokens(bundle), "ms": ms}))
"""


def call(implementation, root, task):
    proc = subprocess.run([sys.executable, "-c", WORKER, str(root), task], cwd=root,
                          env={**os.environ, "PYTHONPATH": str(implementation / "src"),
                               "PYTHONDONTWRITEBYTECODE": "1"},
                          capture_output=True, text=True, encoding="utf-8", check=True, timeout=120)
    return json.loads(proc.stdout.splitlines()[-1])


def evaluate(root, implementations, case, reps):
    group, name, task, expected = case
    samples = {k: [] for k in implementations}
    for rep in range(reps):
        order = list(implementations)
        if rep % 2:
            order.reverse()
        for label in order:
            row = call(implementations[label], root, task)
            row["hits"] = len(set(expected) & set(row["paths"]))
            samples[label].append(row)
    result = {"group": group, "task": name, "prompt": task, "expected": expected}
    for label, rows in samples.items():
        result[label] = {"hits_min": min(r["hits"] for r in rows),
                         "median_ms": round(statistics.median(r["ms"] for r in rows), 3),
                         "estimated_tokens_median": statistics.median(r["estimated_tokens"] for r in rows),
                         "files_median": statistics.median(len(r["paths"]) for r in rows),
                         "samples": rows}
    return result


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=Audit", "-c", "user.email=audit@example.invalid",
                           *args], cwd=root, capture_output=True, check=True, timeout=120)


def large_fixture(root):
    git(root, "init", "-q")
    for i in range(4250):
        folder = root / "src" / f"group_{i // 100:02}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"module_{i:04}.py").write_text(
            f"def calculate_result_{i}():\n    return {i}\n# validate data service response\n",
            encoding="utf-8")
    target = root / "src" / "zz_target.py"
    target.write_text("def validate_response_payload():\n    return True\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "large retrieval fixture")


def summarize(rows):
    output = {}
    for group in dict.fromkeys(r["group"] for r in rows):
        selected = [r for r in rows if r["group"] == group]
        output[group] = {"scenarios": len(selected), "expected": sum(len(r["expected"]) for r in selected)}
        for arm in ("baseline", "candidate"):
            output[group][arm] = {
                "hits": sum(r[arm]["hits_min"] for r in selected),
                "all_targets_tasks": sum(r[arm]["hits_min"] == len(r["expected"]) for r in selected),
                "estimated_tokens_sum": sum(r[arm]["estimated_tokens_median"] for r in selected),
                "file_hints_sum": sum(r[arm]["files_median"] for r in selected),
                "median_ms_sum": round(sum(r[arm]["median_ms"] for r in selected), 3)}
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline-tree", required=True, type=Path)
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    baseline = args.baseline_tree.resolve()
    implementations = {"baseline": baseline, "candidate": CURRENT}
    rows = [evaluate(baseline, implementations, case, args.reps) for case in CASES]
    with tempfile.TemporaryDirectory(prefix="ctxp-large-audit-") as d:
        root = Path(d)
        large_fixture(root)
        expected = ["src/zz_target.py"]
        task = "Fix validate_response_payload to reject an invalid response."
        rows.append(evaluate(root, implementations, ("large", "cold-symbol", task, expected), args.reps))
        rows.append(evaluate(root, implementations, ("large", "cold-path", "Change src/zz_target.py", expected), args.reps))
        start = time.perf_counter()
        proc = subprocess.run([sys.executable, "-m", "contextpilot.cli", "index", str(root)],
                              cwd=root, env={**os.environ, "PYTHONPATH": str(CURRENT / "src")},
                              capture_output=True, text=True, check=True, timeout=180)
        index_ms = (time.perf_counter() - start) * 1000
        with sqlite3.connect(root / ".ai-context" / "index.sqlite") as conn:
            indexed_count = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            target_indexed = bool(conn.execute("SELECT 1 FROM symbols WHERE file_path=? AND name=?",
                                 ("src/zz_target.py", "validate_response_payload")).fetchone())
        if not target_indexed:
            raise RuntimeError("Warm benchmark target was not indexed.")
        rows.append(evaluate(root, implementations, ("large-indexed", "warm-symbol", task, expected), args.reps))
    result = {"baseline_commit": "cc96c40799b4dea57e3e15a2588895fb783d6e2a",
              "repetitions": args.reps, "index_build_ms": round(index_ms, 3),
              "large_fixture_files": 4251, "index_files": indexed_count, "index_target_present": target_indexed, "summary": summarize(rows), "rows": rows,
              "note": "Initial retrieval only; additional scenarios chosen during fix, not independently blinded."}
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print("RETRIEVAL_AUDIT " + json.dumps(result["summary"]))
    print("INDEX_BUILD_MS " + str(result["index_build_ms"]))
    print("INDEX_COVERAGE " + json.dumps({"files":indexed_count,"target_present":target_indexed}))
    for row in rows:
        print("RETRIEVAL_CASE " + json.dumps({k: v if k not in ("baseline", "candidate")
              else {a: b for a, b in v.items() if a != "samples"} for k, v in row.items()}))


if __name__ == "__main__":
    main()
