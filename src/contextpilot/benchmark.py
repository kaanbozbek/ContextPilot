"""`ctxp benchmark` — measure real token savings on your own tasks.

Each task runs in two throwaway Git worktrees at HEAD:
  plain  the agent alone, with ContextPilot files and instructions removed
  ctxp   `ctxp run --execute` (bundle + focused prompt)
Arms alternate order per repetition. Results (total tokens including
subagents and cache reads, turns, duration, changed files) are appended to
`.ai-context/benchmark.jsonl`; `ctxp tokens` and the dashboard read them.
Each run's agent report and diff go to `.ai-context/benchmark/<id>/`, with
an index.md to compare the arms, since fewer tokens only count if the
work is as good.
Nothing in your working tree changes; the worktrees are removed afterwards.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .common import log_error, log_info, run, slugify
from .orchestrator import agent_command
from .runview import agent_message, parse_run_output

# Files that would tell the plain agent about ContextPilot.
_INTEGRATION_PATHS = (".ai-context", ".claude/skills/contextpilot", ".agents/skills/contextpilot",
                      ".github/instructions/contextpilot.instructions.md")
_INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", ".github/copilot-instructions.md")
_HEADING = re.compile(r"^#{1,2} ", re.M)
_GIT_ID = ["-c", "user.name=ctxp-benchmark", "-c", "user.email=ctxp-benchmark@localhost"]


def strip_contextpilot(text: str) -> str:
    """Drop the top-level sections of an instructions file that mention ContextPilot."""
    starts = [m.start() for m in _HEADING.finditer(text)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    sections = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
    keep = [s for s in sections if not re.search(r"contextpilot|\bctxp\b", s, re.I)]
    return "".join(keep).strip()


def _prepare_plain(tree: Path) -> None:
    for rel in _INTEGRATION_PATHS:
        target = tree / rel
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink()
    for rel in _INSTRUCTION_FILES:
        target = tree / rel
        if target.is_file():
            kept = strip_contextpilot(target.read_text(encoding="utf-8", errors="replace"))
            if kept:
                target.write_text(kept + "\n", encoding="utf-8")
            else:
                target.unlink()
    run(["git", "add", "-A"], cwd=tree)
    # A commit on the detached worktree HEAD only; no branch of yours moves.
    run(["git", *_GIT_ID, "commit", "-q", "--no-verify", "-m", "benchmark: plain arm without ContextPilot"],
        cwd=tree)


def _reset(tree: Path) -> None:
    run(["git", "reset", "-q", "--hard", "HEAD"], cwd=tree)
    run(["git", "clean", "-qfd"], cwd=tree)


def _changed(tree: Path) -> list[str]:
    files = run(["git", "diff", "--name-only", "HEAD"], cwd=tree).stdout.splitlines()
    files += run(["git", "ls-files", "--others", "--exclude-standard"], cwd=tree).stdout.splitlines()
    return sorted({f for f in files if f and not f.startswith(".ai-context/")})


def _diff(tree: Path) -> str:
    """Everything the agent changed, new files included (staged only to diff them)."""
    run(["git", "add", "-A", "--", ".", ":!.ai-context"], cwd=tree)
    return run(["git", "diff", "--cached", "HEAD", "--", ".", ":!.ai-context"], cwd=tree).stdout


def _save_artifacts(prefix: Path, report: str, diff: str) -> dict:
    prefix.parent.mkdir(parents=True, exist_ok=True)
    report_path = prefix.with_name(prefix.name + ".md")
    diff_path = prefix.with_name(prefix.name + ".diff")
    report_path.write_text(report or "(no agent report)", encoding="utf-8")
    diff_path.write_text(diff or "", encoding="utf-8")
    return {"report_file": report_path.name, "diff_file": diff_path.name}


def _run_arm(arm: str, tree: Path, task: str, agent: str, executable: str, prefix: Path | None = None) -> dict:
    _reset(tree)
    report = ""
    started = time.monotonic()
    try:
        if arm == "plain":
            proc = subprocess.run(agent_command(executable, agent), cwd=tree,
                                  input=task + "\n\nDo not commit or push.", capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=1800)
            message = agent_message(proc.stdout)
            tokens, turns = message["total_tokens"], message["num_turns"]
            report = message["text"]
        else:
            proc = subprocess.run([sys.executable, "-m", "contextpilot.cli", "run", task, "--agent", agent,
                                   "--execute"], cwd=tree, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=1800,
                                  env={**os.environ, "NO_COLOR": "1"})
            parsed = parse_run_output(proc.stdout + "\n" + proc.stderr)
            tokens, turns = parsed["total_tokens"], parsed["num_turns"]
            report = parsed["agent_text"]
        exit_code = proc.returncode
        error = "" if tokens is not None else ((proc.stderr or "") + (proc.stdout or "")).strip()[-400:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        log_error(f"{arm} run did not complete: {exc}")
        tokens = turns = None
        exit_code = -1
        error = str(exc)
    row = {"arm": arm, "total_tokens": tokens, "num_turns": turns, "exit_code": exit_code,
           "duration_seconds": round(time.monotonic() - started, 1), "changed_files": _changed(tree)}
    if error:
        row["error"] = error
        log_error(f"{arm} run gave no token data: {error.splitlines()[-1] if error.splitlines() else '?'}")
    if prefix is not None:
        row.update(_save_artifacts(prefix, report or error, _diff(tree)))
    _reset(tree)
    return row


def _write_index(runs_dir: Path, rows: list[dict]) -> None:
    """One page listing every run, grouped by task, so both arms can be compared side by side."""
    lines = ["# ContextPilot benchmark", "",
             "Compare the reports and diffs of both arms before trusting the token numbers.", ""]
    for task_id in dict.fromkeys(r["task_id"] for r in rows):
        task_rows = [r for r in rows if r["task_id"] == task_id]
        lines += [f"## {task_rows[0]['task']}", "", "| Arm | Rep | Tokens | Turns | Files changed | Report | Diff |",
                  "|---|---|---|---|---|---|---|"]
        for r in sorted(task_rows, key=lambda r: (r["arm"], r["rep"])):
            tokens = f"{r['total_tokens']:,}" if isinstance(r.get("total_tokens"), int) else "—"
            files = ", ".join(r.get("changed_files") or []) or "none"
            report = f"[report]({r['report_file']})" if r.get("report_file") else "—"
            diff = f"[diff]({r['diff_file']})" if r.get("diff_file") else "—"
            lines.append(f"| {r['arm']} | {r['rep']} | {tokens} | {r.get('num_turns') or '—'} | {files} | {report} | {diff} |")
        lines.append("")
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "index.md").write_text("\n".join(lines), encoding="utf-8")


def run_benchmark(root: Path, tasks: list[str], agent: str, reps: int, yes: bool) -> int:
    from .tokens import summarize_benchmark
    tasks = [t.strip() for t in tasks if t.strip()]
    if not tasks:
        log_error("Give at least one --task.")
        return 2
    if run(["git", "rev-parse", "--verify", "HEAD"], cwd=root).returncode:
        log_error("Benchmark needs a Git repository with at least one commit.")
        return 2
    executable = shutil.which(agent)
    if not executable:
        log_error(f"{agent} CLI not found. Install and authenticate it first.")
        return 2
    total_runs = len(tasks) * reps * 2
    if not yes:
        print(f"This runs {total_runs} real {agent} sessions ({len(tasks)} task(s) x {reps} rep(s) x 2 arms) "
              f"in throwaway worktrees and uses your {agent} quota/tokens.\nRe-run with --yes to start.")
        return 0
    base = Path(tempfile.mkdtemp(prefix="ctxp-bench-"))
    trees = {"plain": base / "plain", "ctxp": base / "ctxp"}
    out = root / ".ai-context" / "benchmark.jsonl"
    out.parent.mkdir(exist_ok=True)
    rows = []
    try:
        for tree in trees.values():
            added = run(["git", "worktree", "add", "-q", "--detach", str(tree), "HEAD"], cwd=root)
            if added.returncode:
                log_error(f"git worktree add failed: {added.stderr.strip()}")
                return 2
        _prepare_plain(trees["plain"])
        bench_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        runs_dir = root / ".ai-context" / "benchmark" / bench_id
        done = 0
        for rep in range(1, reps + 1):
            for task in tasks:
                order = ("plain", "ctxp") if rep % 2 else ("ctxp", "plain")
                for arm in order:
                    done += 1
                    log_info(f"[{done}/{total_runs}] {arm:<5} rep {rep}: {task[:70]}")
                    task_id = slugify(task)[:48]
                    row = _run_arm(arm, trees[arm], task, agent, executable,
                                   prefix=runs_dir / f"{task_id}_{arm}_r{rep}")
                    row.update(benchmark_id=bench_id, timestamp=datetime.now(timezone.utc).isoformat(),
                               agent=agent, rep=rep, task_id=task_id, task=task[:500])
                    rows.append(row)
                    with out.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    tokens = row["total_tokens"]
                    print(f"    {tokens:,} tokens, {row['num_turns']} turns, {row['duration_seconds']}s, "
                          f"{len(row['changed_files'])} file(s) changed, exit {row['exit_code']}"
                          if isinstance(tokens, int) else f"    no token data (exit {row['exit_code']})",
                          flush=True)
    finally:
        for tree in trees.values():
            run(["git", "worktree", "remove", "--force", str(tree)], cwd=root)
        run(["git", "worktree", "prune"], cwd=root)
        shutil.rmtree(base, ignore_errors=True)
    if rows:
        _write_index(runs_dir, rows)
    summary = summarize_benchmark(rows)
    print("\nResult (average total tokens per run, incl. subagents and cache reads):")
    if not summary:
        print("  Not enough successful runs in both arms to compare.")
        return 1
    for task in summary["tasks"]:
        print(f"  {task['task_id'][:40]:<40} plain {task['plain_avg']:>9,}  ctxp {task['ctxp_avg']:>9,}  "
              f"{task['saving_pct']:+.1f}% saved")
    word = "fewer" if summary["saving_pct"] >= 0 else "MORE"
    print(f"\nContextPilot used {abs(summary['saving_pct']):.1f}% {word} tokens than the plain agent "
          f"across {len(summary['tasks'])} task(s). Check the changed files above to make sure both arms "
          f"actually did the task; token savings mean nothing if quality dropped.")
    log_info(f"Saved to {out.relative_to(root)}; `ctxp tokens` and the dashboard show the running totals.")
    log_info(f"Reports and diffs to compare: {(runs_dir / 'index.md').relative_to(root)}")
    return 0
