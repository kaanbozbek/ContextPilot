"""Paired real-agent benchmark: isolated clones, explicit model and external quality verifier."""
from __future__ import annotations

import hashlib
import json
import uuid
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
_MANAGED = re.compile(r"<!-- BEGIN CONTEXTPILOT MANAGED SECTION -->.*?<!-- END CONTEXTPILOT MANAGED SECTION -->|<!-- (?:ctxp|ai-context):begin:([^>]+?) -->.*?<!-- (?:ctxp|ai-context):end:\1 -->", re.S)
_HEADING = re.compile(r"^#{1,2} .+$", re.M)
_GIT_ID = ["-c", "user.name=ctxp-benchmark", "-c", "user.email=ctxp-benchmark@localhost"]


def strip_contextpilot(text: str) -> str:
    """Remove managed blocks and dedicated legacy headings, not mixed instructions."""
    text = _MANAGED.sub("", text)
    starts = [m.start() for m in _HEADING.finditer(text)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    sections = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
    return "".join(s for s in sections if not re.match(
        r"^#{1,2} ContextPilot(?: Instructions)?\s*(?:\n|$)", s, re.I)).strip()


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=tree, check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120).stdout


def _prepare_plain(tree: Path) -> None:
    # Identical neutral checkout in both arms; isolate the runner/bundle effect.
    for rel in _INTEGRATION_PATHS:
        target = tree / rel
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    for rel in _INSTRUCTION_FILES:
        target = tree / rel
        if target.is_file() and not target.is_symlink():
            original = target.read_text(encoding="utf-8", errors="replace")
            kept = strip_contextpilot(original)
            if kept != original.strip():
                if kept:
                    target.write_text(kept + "\n", encoding="utf-8")
                else:
                    target.unlink()
    _git(tree, "add", "-A")
    if _git(tree, "status", "--porcelain").strip():
        subprocess.run(["git", *_GIT_ID, "-c", "core.hooksPath=" + os.devnull, "commit", "-q",
                        "--no-verify", "-m", "benchmark: neutral instructions"], cwd=tree, check=True,
                       capture_output=True, timeout=120,
                       env={**os.environ, "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
                            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"})


def _fresh_clone(root: Path, tree: Path, commit: str) -> str:
    """Separate Git objects, index, refs and ignored files per invocation.
    This is filesystem isolation, not an OS sandbox."""
    _git(root, "clone", "--no-local", "--no-checkout", "--", str(root), str(tree))
    _git(tree, "checkout", "--detach", commit)
    _git(tree, "remote", "remove", "origin")
    _prepare_plain(tree)
    return _git(tree, "rev-parse", "HEAD").strip()


def _verify(tree: Path, script: Path | None, expected_sha256: str | None = None) -> dict:
    if script is None:
        return {"quality_status": "unverified", "verifier_exit_code": None}
    try:
        if expected_sha256 is not None and hashlib.sha256(script.read_bytes()).hexdigest() != expected_sha256:
            return {"quality_status": "error", "verifier_exit_code": None}
        result = subprocess.run([sys.executable, "-I", str(script), str(tree)], cwd=tree,
                                capture_output=True, timeout=600)
        if expected_sha256 is not None and hashlib.sha256(script.read_bytes()).hexdigest() != expected_sha256:
            return {"quality_status": "error", "verifier_exit_code": None}
        return {"quality_status": "passed" if result.returncode == 0 else "failed",
                "verifier_exit_code": result.returncode}
    except (OSError, subprocess.TimeoutExpired):
        return {"quality_status": "error", "verifier_exit_code": None}


def _changed(tree: Path, baseline: str = "HEAD") -> list[str]:
    files = _git(tree, "diff", "--name-only", baseline).splitlines()
    files += _git(tree, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted({f for f in files if f and not f.startswith(".ai-context/")})


def _diff(tree: Path, baseline: str = "HEAD") -> str:
    """Everything the agent changed, new files included (staged only to diff them)."""
    _git(tree, "add", "-A", "--", ".", ":!.ai-context")
    return _git(tree, "diff", "--cached", baseline, "--", ".", ":!.ai-context")


def _save_artifacts(prefix: Path, report: str, diff: str) -> dict:
    prefix.parent.mkdir(parents=True, exist_ok=True)
    report_path = prefix.with_name(prefix.name + ".md")
    diff_path = prefix.with_name(prefix.name + ".diff")
    report_path.write_text(report or "(no agent report)", encoding="utf-8")
    diff_path.write_text(diff or "", encoding="utf-8")
    return {"report_file": report_path.name, "diff_file": diff_path.name}


def _run_arm(arm: str, tree: Path, task: str, agent: str, executable: str,
             baseline: str, model: str, verifier: Path | None, prefix: Path,
             verifier_sha256: str | None = None) -> dict:
    report = ""
    started = time.monotonic()
    tokens = turns = None
    exit_code = -1
    denied = False
    try:
        if arm in ("plain", "policy"):
            from .orchestrator import REPORT_RULE
            prompt = task + "\n\nDo not commit or push."
            if arm == "policy":
                prompt += " " + REPORT_RULE
            proc = subprocess.run(agent_command(executable, agent, model=model), cwd=tree,
                                  input=prompt, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=1800)
            message = agent_message(proc.stdout)
            tokens, turns = message["total_tokens"], message["num_turns"]
            report = message["text"]
            denied = bool(message["denials"] or message["is_error"])
        else:
            proc = subprocess.run([sys.executable, "-m", "contextpilot.cli", "run", task, "--agent", agent,
                                   "--model", model, "--context", "classic" if arm == "fixed" else "auto", "--execute"], cwd=tree, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=1800,
                                  env={**os.environ, "NO_COLOR": "1"})
            parsed = parse_run_output(proc.stdout + "\n" + proc.stderr)
            tokens, turns = parsed["total_tokens"], parsed["num_turns"]
            report = parsed["agent_text"]
            denied = bool(parsed["denials"] or (parsed["telemetry"] or {}).get("permission_denials"))
        exit_code = proc.returncode
    except (OSError, subprocess.TimeoutExpired):
        log_error(f"{arm} invocation failed or timed out.")
    duration = round(time.monotonic() - started, 3)
    changed = _changed(tree, baseline)
    committed = _git(tree, "rev-parse", "HEAD").strip() != baseline
    artifacts = _save_artifacts(prefix, report, _diff(tree, baseline))
    quality = _verify(tree, verifier, verifier_sha256)
    if exit_code or denied or committed:
        quality["quality_status"] = "failed"
    return {"arm": arm, "total_tokens": tokens, "num_turns": turns, "exit_code": exit_code,
            "duration_seconds": duration, "changed_files": changed,
            "permission_denied": denied, "unexpected_commit": committed, **artifacts, **quality}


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


def run_benchmark(root: Path, tasks: list[str], agent: str, reps: int, yes: bool,
                  model: str | None = None, verify_scripts: list[str] | None = None,
                  policy_control: bool = False, fixed_control: bool = False) -> int:
    from .tokens import summarize_benchmark, benchmark_quality
    root = root.resolve()
    tasks = [t.strip() for t in tasks if t.strip()]
    if not tasks or not 1 <= reps <= 20:
        log_error("Give at least one --task and 1–20 repetitions.")
        return 2
    if not model or not model.strip():
        log_error("Pin the same provider model for every arm with --model.")
        return 2
    scripts = [Path(p).resolve() for p in (verify_scripts or [])]
    if scripts and len(scripts) not in (1, len(tasks)):
        log_error("Supply one --verify-script for all tasks, or one per task.")
        return 2
    if any(not p.is_file() or p.is_relative_to(root) for p in scripts):
        log_error("Verifier must be an existing trusted Python script outside the project.")
        return 2
    commit = _git(root, "rev-parse", "--verify", "HEAD").strip()
    arms = ["plain", "ctxp"] + (["policy"] if policy_control else []) + (["fixed"] if fixed_control else [])
    total_runs = len(tasks) * reps * len(arms)
    if not yes:
        print(f"This runs {total_runs} real {agent} sessions at {commit[:8]} with model {model}. "
              "Each starts in a new clone. Re-run with --yes to spend agent quota.")
        if not scripts:
            print("No independent verifier: results will be unverified, with no savings claim.")
        return 0
    executable = shutil.which(agent)
    if not executable:
        log_error(f"{agent} CLI not found. Install and authenticate it first.")
        return 2
    executable = str(Path(executable).resolve())
    version_result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=30)
    if version_result.returncode or not version_result.stdout.strip():
        log_error("Cannot identify provider CLI version.")
        return 2
    cli_version = version_result.stdout.strip()
    out = root / ".ai-context" / "benchmark.jsonl"
    out.parent.mkdir(exist_ok=True)
    bench_id = uuid.uuid4().hex
    runs_dir = out.parent / "benchmark" / bench_id
    rows = []
    with tempfile.TemporaryDirectory(prefix="ctxp-bench-") as d:
        base = Path(d)
        snapshots = []
        for i, script in enumerate(scripts):
            copy = base / f"oracle-{i}.py"
            shutil.copyfile(script, copy)
            snapshots.append((copy, hashlib.sha256(copy.read_bytes()).hexdigest()))
        done = 0
        for rep in range(1, reps + 1):
            for idx, task in enumerate(tasks):
                shift = (rep - 1) % len(arms)
                order = arms[shift:] + arms[:shift]
                task_id = f"{slugify(task)[:32]}-{hashlib.sha256(task.encode()).hexdigest()[:12]}-{idx}"
                verifier, digest = snapshots[0 if len(snapshots) == 1 else idx] if snapshots else (None, None)
                for arm in order:
                    done += 1
                    log_info(f"[{done}/{total_runs}] {arm} rep {rep}: {task[:70]}")
                    tree = base / f"run-{done}"
                    try:
                        baseline = _fresh_clone(root, tree, commit)
                        row = _run_arm(arm, tree, task, agent, executable, baseline, model, verifier,
                                       runs_dir / f"{task_id}_{arm}_r{rep}", verifier_sha256=digest)
                        if verifier and hashlib.sha256(verifier.read_bytes()).hexdigest() != digest:
                            row["quality_status"] = "error"
                    except (OSError, subprocess.SubprocessError, ValueError):
                        row = {"arm": arm, "total_tokens": None, "num_turns": None,
                               "exit_code": -1, "quality_status": "error", "changed_files": []}
                    finally:
                        shutil.rmtree(tree, ignore_errors=True)
                    row.update(schema_version=2, benchmark_id=bench_id, source_commit=commit,
                               model=model, cli_version=cli_version, verifier_sha256=digest,
                               expected_reps=reps, expected_tasks=len(tasks),
                               timestamp=datetime.now(timezone.utc).isoformat(),
                               agent=agent, rep=rep, task_id=task_id, task=task)
                    rows.append(row)
                    with out.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    print(f"    {row['total_tokens']} tokens; quality={row['quality_status']}; exit={row['exit_code']}", flush=True)
    _write_index(runs_dir, rows)
    print("\nAll attempts (including failures and missing usage):")
    print(json.dumps(benchmark_quality(rows), indent=2))
    summary = summarize_benchmark(rows)
    if fixed_control:
        fixed_rows = [{**r, "arm": "ctxp" if r["arm"] == "fixed" else "plain"}
                      for r in rows if r["arm"] in ("plain", "fixed")]
        print("Classic bundle control (same quality gate): " + json.dumps(summarize_benchmark(fixed_rows)))
    if summary is None:
        print("No savings claim: one or more planned pairs lack complete, independently verified success.")
        return 1
    print(json.dumps(summary, indent=2))
    log_info(f"Reports and diffs: {(runs_dir / 'index.md').relative_to(root)}")
    return 0
