"""Opt-in local agent runner. No second LLM, permission bypass, or auto-commit."""
from __future__ import annotations
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .bundle import build_bundle
from .common import run, is_git_repo, log_error, log_info
from .intent import classify_intent
from .impact import classify_changed_files
from .test_impact import detect_test_commands


def agent_command(executable: str, agent: str) -> list[str]:
    if agent == "codex":
        return [executable, "exec", "--json", "--sandbox", "workspace-write", "-"]
    if agent == "claude":
        return [executable, "-p", "--output-format", "json", "--permission-mode", "default"]
    raise ValueError("Unsupported agent")


def parse_usage(agent: str, output: str) -> dict:
    """Provider-reported fields only; missing values are not zero."""
    if agent == "codex":
        usage = {}
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "turn.completed":
                for key, value in (event.get("usage") or {}).items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        usage[key] = usage.get(key, 0) + value
        return usage
    try:
        event = json.loads(output)
    except ValueError:
        return {}
    usage = (event.get("usage") or {}) if isinstance(event, dict) else {}
    return {k: v for k, v in usage.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def changed_paths(root: Path) -> list[str]:
    files = run(["git", "diff", "--name-only", "-z", "HEAD"], cwd=root).stdout.split("\0")
    new = run(["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=root).stdout.split("\0")
    return sorted({p for p in files + new if p and not p.startswith(".ai-context/")})


def run_checks(root: Path, paths: list[str]) -> list[dict]:
    import shlex
    commands, _ = detect_test_commands(root, set(classify_changed_files(paths, root)))
    results = []
    for cmd in commands:
        args = shlex.split(cmd)
        executable = shutil.which(args[0])
        if not executable:
            results.append({"command": cmd, "status": "missing"})
            continue
        try:
            completed = subprocess.run([executable, *args[1:]], cwd=root, timeout=600)
            results.append({"command": cmd, "status": "passed" if completed.returncode == 0 else "failed",
                            "exit_code": completed.returncode})
        except (OSError, subprocess.TimeoutExpired):
            results.append({"command": cmd, "status": "error"})
    return results


def run_agent(root: Path, task: str, agent: str, execute: bool, check: bool) -> int:
    root = root.resolve()
    if not task.strip():
        log_error("Task is required.")
        return 2
    bundle = build_bundle(root, task, "auto")
    if not execute:
        print(bundle)
        log_info("Preparation only. Add --execute to invoke the selected agent.")
        return 0
    if not is_git_repo(root) or run(["git", "rev-parse", "--verify", "HEAD"], cwd=root).returncode:
        log_error("Execution requires a Git repository with an initial commit.")
        return 2
    if changed_paths(root):
        log_error("Commit or stash existing changes before automated execution; interactive usage is unaffected.")
        return 2
    executable = shutil.which(agent)
    if not executable:
        log_error(f"{agent} CLI not found. Install and authenticate it first.")
        return 2
    prompt = ("The fresh ContextPilot bundle is already provided below. Do not regenerate it. "
              "Use it as retrieval hints, verify actual code and user intent, preserve unrelated behavior. "
              "Do not commit or push. Report checks honestly.\n\n" + bundle)
    started = time.monotonic()
    try:
        result = subprocess.run(agent_command(executable, agent), cwd=root, input=prompt,
                                text=True, encoding="utf-8", errors="replace",
                                stdout=subprocess.PIPE)
    except OSError as exc:
        log_error(f"Could not start {agent}: {exc}")
        return 2
    print(result.stdout)
    paths = changed_paths(root)
    checks = run_checks(root, paths) if check and result.returncode == 0 else []
    telemetry = {"timestamp": datetime.now(timezone.utc).isoformat(), "agent": agent,
                 "mode": classify_intent(task)["mode"], "duration_seconds": round(time.monotonic()-started, 2),
                 "agent_exit_code": result.returncode, "usage": parse_usage(agent, result.stdout),
                 "changed_files_count": len(paths), "checks": checks, "checks_requested": check}
    log_dir = root / ".ai-context"
    log_dir.mkdir(exist_ok=True)
    with (log_dir / "agent-usage.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(telemetry, ensure_ascii=False) + "\n")
    print(json.dumps(telemetry, indent=2))
    if result.returncode:
        return 1
    if check and (not checks or any(c["status"] != "passed" for c in checks)):
        log_error("No complete successful automated check set; inspect results.")
        return 1
    return 0
