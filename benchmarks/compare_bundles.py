"""Repeatable, no-LLM comparison of baseline and candidate bundle preparation.

Run from candidate checkout:
  python benchmarks/compare_bundles.py --baseline-tree /path/to/baseline
Both implementations query the same unchanged baseline tree and synthetic fixture.
Measured tokens are estimated context size, NOT actual model usage.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile

CANDIDATE = Path(__file__).resolve().parents[1]
REPO_TASKS = [
    ("literal", 'Change the heading "# ContextPilot Bundle"', ["src/contextpilot/bundle.py"]),
    ("explain", "Explain how rank_files ranks files by technical terms", ["src/contextpilot/ranking.py"]),
    ("cross-cutting", "Refactor token estimation and token budget reporting across the repository",
     ["src/contextpilot/tokens.py", "src/contextpilot/budget.py"]),
    ("routing-tr", "Buton rengini değiştir", []),
]
FIXTURE_TASKS = [
    ("literal", 'Change the empty-state message "No services match these filters."', ["src/ui.py"]),
    ("explain", "Explain how calculate_score works", ["src/scoring.py"]),
    ("cross-cutting", "Refactor authentication across all services", ["src/auth.py", "src/services.py", "tests/test_auth.py"]),
]
WORKER = r"""
import json, sys, time
from pathlib import Path
from contextpilot.bundle import build_bundle
from contextpilot.tokens import estimate_tokens
root = Path(sys.argv[1])
task = sys.argv[2]
start = time.perf_counter()
bundle = build_bundle(root, task, "auto")
elapsed = (time.perf_counter() - start) * 1000
print(json.dumps({"bundle": bundle, "estimated_tokens": estimate_tokens(bundle), "ms": elapsed}, ensure_ascii=False))
"""


def make_fixture(root: Path) -> None:
    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "src/ui.py").write_text('EMPTY = "No services match these filters."\n', encoding="utf-8")
    (root / "src/scoring.py").write_text("def calculate_score(values): return sum(values)\n", encoding="utf-8")
    for path in ("src/auth.py", "src/services.py", "tests/test_auth.py"):
        (root / path).write_text("def authentication(): pass\n", encoding="utf-8")
    for i in range(80):
        (root / "src" / f"decoy_{i:02}.py").write_text(
            f"# services match filters; score; message; random feature {i}\n", encoding="utf-8")


def run_once(implementation: Path, root: Path, task: str) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(implementation / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run([sys.executable, "-c", WORKER, str(root), task],
                            env=env, cwd=root, check=True, capture_output=True, text=True, encoding="utf-8")
    return json.loads(result.stdout.splitlines()[-1])


def relevant_paths(bundle: str) -> set[str]:
    # Count only file hints in this section, not an incidental path in a
    # suggested search or original prompt.
    match = re.search(r"^## Likely Relevant Files\n(.*?)(?=^## |\Z)", bundle, re.M | re.S)
    return set(re.findall(r"^- \x60([^\x60\n]+)\x60", match.group(1), re.M)) if match else set()


def compare(baseline: Path, root: Path, dataset: str, tasks: list, repeats: int) -> list[dict]:
    rows = []
    implementations = {"baseline": baseline, "candidate": CANDIDATE}
    for name, task, expected in tasks:
        values = {k: [] for k in implementations}
        for trial in range(repeats):
            order = ["baseline", "candidate"] if trial % 2 == 0 else ["candidate", "baseline"]
            for key in order:
                r = run_once(implementations[key], root, task)
                paths = relevant_paths(r["bundle"])
                values[key].append({"estimated_tokens": r["estimated_tokens"], "ms": r["ms"],
                                    "hits": len(paths.intersection(expected)),
                                    "files": len(paths)})
        summary = {}
        for key, samples in values.items():
            summary[key] = {
                "estimated_tokens": statistics.median(x["estimated_tokens"] for x in samples),
                "median_ms": round(statistics.median(x["ms"] for x in samples), 3),
                "expected_hits_min": min(x["hits"] for x in samples),
                "file_hints_median": statistics.median(x["files"] for x in samples),
                "samples": samples,
            }
        rows.append({"dataset": dataset, "task": name, "prompt": task, "expected_paths": expected,
                     "expected_count": len(expected), **summary})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-tree", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error("repeats must be 1–20")
    baseline = args.baseline_tree.resolve()
    with tempfile.TemporaryDirectory() as directory:
        fixture = Path(directory)
        make_fixture(fixture)
        rows = compare(baseline, baseline, "repository", REPO_TASKS, args.repeats)
        rows += compare(baseline, fixture, "synthetic", FIXTURE_TASKS, args.repeats)
    data = {"metric": "initial bundle only; not provider token consumption",
            "repeats": args.repeats, "rows": rows}
    if args.output:
        args.output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print("BENCHMARK_RESULT " + json.dumps(data, ensure_ascii=False))
    for row in rows:
        a, b = row["baseline"], row["candidate"]
        print(f"{row['dataset']}/{row['task']}: {a['estimated_tokens']} -> {b['estimated_tokens']} estimated tokens; "
              f"{a['median_ms']} -> {b['median_ms']} ms; "
              f"hits {a['expected_hits_min']} -> {b['expected_hits_min']} of {row['expected_count']}")


if __name__ == "__main__":
    main()
