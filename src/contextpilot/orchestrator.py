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
from .runview import agent_message
from .usage_budget import TokenBudget, provider_usage
from .repair import (MAX_REPAIRS, check_state, combine_usage, failure_signature,
                     public_checks, repair_prompt, stop_reason)


# Short reports and focused exploration are where most of the token savings come from.
REPORT_RULE = ("Do not spawn subagents for small tasks. End with a short plain report (under 150 words): "
               "files changed, what changed, checks run and their result. No tables or headings unless asked. "
               "If you need a decision from the user, end with one clear question; they can reply and you "
               "will continue this session.")


def bypass_location(root: Path, task: str, targets) -> str:
    """One line naming the declaration the router already verified, so a
    localized task skips the agent's own search turn. Empty if unknown."""
    if not targets:
        return ""
    from .ranking import _identifiers, declaration_anchor
    from .test_impact import targeted_test_commands
    target = targets[0]
    anchor = declaration_anchor(root, target, _identifiers(task))
    line = f"Location (verified): `{target}`" + (f" L{anchor[0]}: {anchor[1][:90]}" if anchor else "")
    tests = targeted_test_commands(root, [target], limit=2)
    return line + (f"\nTargeted check: `{tests[0]}`" if tests else "")


def agent_command(executable: str, agent: str, resume: str | None = None, model: str | None = None) -> list[str]:
    """`resume` continues an earlier agent session (Claude session id /
    Codex thread id) so the user can answer the agent's question."""
    if agent == "codex":
        cmd = [executable, "exec", "--json", "--sandbox", "workspace-write"]
        if model:
            cmd += ["--model", model]
        return cmd + (["resume", resume, "-"] if resume else ["-"])
    if agent == "claude":
        # Headless (-p) runs cannot answer permission prompts, so "default" denies
        # every edit. acceptEdits allows file edits in the project; shell commands
        # still need an explicit allow rule.
        cmd = [executable, "-p", "--output-format", "json", "--permission-mode", "acceptEdits"]
        if model:
            cmd += ["--model", model]
        return cmd + (["--resume", resume] if resume else [])
    raise ValueError("Unsupported agent")


def parse_usage(agent: str, output: str) -> dict:
    """Shared strict provider accounting for runner, budget and benchmark."""
    return provider_usage(agent, output)


def changed_paths(root: Path) -> list[str]:
    files = run(["git", "diff", "--name-only", "-z", "HEAD"], cwd=root).stdout.split("\0")
    new = run(["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=root).stdout.split("\0")
    return sorted({p for p in files + new if p and not p.startswith(".ai-context/")})


def detected_checks(root: Path, paths: list[str]) -> list[str]:
    commands, _ = detect_test_commands(root, set(classify_changed_files(paths, root)))
    return commands


def run_checks(root: Path, paths: list[str], commands: list[str] | None = None,
               fingerprint: bool = False) -> list[dict]:
    import hashlib
    import shlex
    import tempfile
    if commands is None:
        commands = detected_checks(root, paths)
    results = []
    for cmd in commands:
        args = shlex.split(cmd)
        executable = shutil.which(args[0])
        if not executable:
            results.append({"command": cmd, "status": "missing"})
            continue
        try:
            if fingerprint:
                # File-backed capture avoids unbounded memory growth from test logs.
                # Only a hash of the last 8 KiB survives; no logs sent to the agent.
                with tempfile.TemporaryFile() as output:
                    completed = subprocess.run([executable, *args[1:]], cwd=root, timeout=600,
                                               stdout=output, stderr=subprocess.STDOUT)
                    size = output.tell()
                    output.seek(max(0, size - 8192))
                    digest = hashlib.sha256(output.read()).hexdigest()
            else:
                completed = subprocess.run([executable, *args[1:]], cwd=root, timeout=600)
                digest = None
            item = {"command": cmd, "status": "passed" if completed.returncode == 0 else "failed",
                    "exit_code": completed.returncode}
            if digest:
                item["diagnostic_hash"] = digest
            results.append(item)
            log_info(f"Check: {cmd} — {item['status']}")
        except (OSError, subprocess.TimeoutExpired):
            results.append({"command": cmd, "status": "error"})
    return results


def run_agent(root: Path, task: str, agent: str, execute: bool, check: bool, review: bool = False,
              resume: str | None = None, repair: int = 0, token_budget: int | None = None,
              *, _workflow: bool = False, _record_callback=None, model: str | None = None,
              context_mode: str = "auto") -> int:
    root = root.resolve()
    if token_budget is not None and (not isinstance(token_budget, int)
                                     or isinstance(token_budget, bool) or token_budget <= 0):
        log_error("Token budget must be a positive integer.")
        return 2
    budget = TokenBudget(agent, token_budget)
    if not isinstance(repair, int) or isinstance(repair, bool) or not 0 <= repair <= MAX_REPAIRS:
        log_error(f"Repair attempts must be between 0 and {MAX_REPAIRS}.")
        return 2
    if repair and (not execute or resume):
        log_error("Repair requires --execute on a new task; it cannot be used with --resume.")
        return 2
    check = check or bool(repair)
    if not task.strip():
        log_error("Task is required.")
        return 2
    if resume:
        execute = True  # a reply always goes to the running agent session
    from .router import MODES, Route, route_context
    from .tokens import estimate_tokens
    if context_mode not in MODES:
        log_error("Invalid context mode.")
        return 2
    routing_started = time.monotonic()
    route = Route("resume", "continue existing session") if resume else route_context(root, task, context_mode)
    routing_ms = round((time.monotonic() - routing_started) * 1000, 3)
    bundle_started = time.monotonic()
    bundle = "" if route.mode in ("resume", "bypass") else build_bundle(
        root, task, "auto", context_mode=route.mode)
    context_info = {"requested": context_mode, "selected": route.mode, "reason": route.reason,
                    "verified_targets": list(route.verified_targets), "routing_ms": routing_ms,
                    "bundle_ms": round((time.monotonic() - bundle_started) * 1000, 3),
                    "bundle_estimated_tokens": estimate_tokens(bundle) if bundle else 0}
    log_info(f"Context route: {route.mode} ({route.reason})")
    if not execute:
        if token_budget is not None:
            log_error("Token budget requires --execute or --resume.")
            return 2
        print(bundle or task)
        print(json.dumps({"context_route": context_info}, ensure_ascii=False))
        log_info("Preparation only. Add --execute to invoke the selected agent.")
        return 0
    if not is_git_repo(root) or run(["git", "rev-parse", "--verify", "HEAD"], cwd=root).returncode:
        log_error("Execution requires a Git repository with an initial commit.")
        return 2
    # A reply continues the same task, so the agent's own earlier edits may be present.
    if not resume and not _workflow and changed_paths(root):
        log_error("Commit or stash existing changes before automated execution; interactive usage is unaffected.")
        return 2
    executable = shutil.which(agent)
    if not executable:
        log_error(f"{agent} CLI not found. Install and authenticate it first.")
        return 2
    if resume:
        prompt = ("The user replied to your last message. Continue the same task in this project. "
                  "Do not commit or push. " + REPORT_RULE + "\n\nUser reply:\n" + task)
    elif route.mode == "bypass":
        prompt = task + "\n\nDo not commit or push. " + REPORT_RULE
        location = bypass_location(root, task, route.verified_targets)
        if location:
            prompt += "\n\n" + location
    else:
        prompt = ("The ContextPilot bundle below contains optional discovery hints. Use them when helpful; "
                  "native search and source inspection remain available. Verify code before editing, "
                  "preserve unrelated behavior, do not commit or push. If needed use ctxp expand "
                  "or contextpilot_expand_context via MCP. " + REPORT_RULE + "\n\n" + bundle)
    started = time.monotonic()
    try:
        result = subprocess.run(agent_command(executable, agent, resume, model), cwd=root, input=prompt,
                                text=True, encoding="utf-8", errors="replace",
                                stdout=subprocess.PIPE, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log_error(f"Agent failed to complete: {exc}")
        return 2
    paths = changed_paths(root)
    message = agent_message(result.stdout)
    usage_records = [parse_usage(agent, result.stdout)]
    budget.record("initial", usage_records[0], reported_total=message.get("total_tokens"))
    turns = [message["num_turns"]]
    denials = [d["tool"] for d in message["denials"]]
    session = message.get("session_id") or resume
    repair_data = {"requested": repair, "attempted": 0, "status": "disabled", "rounds": []}
    checks = []
    if repair:
        repair_data["status"] = "agent_error" if result.returncode or message["is_error"] else "agent_blocked"
        if not result.returncode and not message["is_error"] and not denials:
            plan = detected_checks(root, paths)
            seen: set[str] = set()
            while True:
                checks = run_checks(root, paths, commands=plan, fingerprint=True)
                repair_data["rounds"].append({"round": repair_data["attempted"],
                                              "checks": public_checks(checks)})
                reason = stop_reason(checks, repair_data["attempted"], repair,
                                     {**message, "session_id": session}, seen)
                if reason:
                    repair_data["status"] = reason
                    break
                budget_reason = budget.block_reason("repair")
                if budget_reason:
                    repair_data["status"] = budget_reason
                    break
                seen.add(failure_signature(checks))
                repair_data["attempted"] += 1
                log_info(f"Repair attempt {repair_data['attempted']}/{repair}")
                try:
                    result = subprocess.run(agent_command(executable, agent, session, model), cwd=root,
                                            input=repair_prompt(checks), text=True, encoding="utf-8",
                                            errors="replace", stdout=subprocess.PIPE, timeout=1800)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    log_error(f"Repair invocation failed: {exc}")
                    repair_data["status"] = "agent_error"
                    budget.record("repair", {})
                    paths = changed_paths(root)
                    checks = []
                    break
                message = agent_message(result.stdout)
                session = message.get("session_id") or session
                usage_records.append(parse_usage(agent, result.stdout))
                budget.record("repair", usage_records[-1], reported_total=message.get("total_tokens"))
                turns.append(message["num_turns"])
                denials.extend(d["tool"] for d in message["denials"])
                paths = changed_paths(root)
                if result.returncode or message["is_error"] or message["denials"]:
                    repair_data["status"] = "agent_error" if result.returncode or message["is_error"] else "agent_blocked"
                    # Earlier checks no longer describe the final working tree.
                    checks = []
                    break
                # Do not let a changed file set silently drop a previously selected check.
                plan = list(dict.fromkeys(plan + detected_checks(root, paths)))
        checks = public_checks(checks)
        log_info(f"Repair loop stopped: {repair_data['status']}")
    elif check and result.returncode == 0 and not message["is_error"] and not denials:
        checks = run_checks(root, paths)
    print(result.stdout)
    from .specialists import select_specialist, run_review
    import uuid
    role = select_specialist(task) if review else None
    review_data = {"requested": review, "role": role, "status": "skipped", "usage": {}}
    review_eligible = bool(role and paths and result.returncode == 0 and not message["is_error"] and not denials
                           and (not repair or repair_data["status"] == "passed"))
    review_blocked = budget.block_reason("review") if review_eligible else None
    if review_blocked:
        review_data["status"] = review_blocked
        log_info(f"Specialist review skipped: {review_blocked}")
    if review_eligible and not review_blocked:
        try:
            reviewed = run_review(root, executable, agent, task, paths, role)
            print(f"\nSpecialist review ({role}):\n{reviewed.stdout}")
            review_message = agent_message(reviewed.stdout)
            review_usage = parse_usage(agent, reviewed.stdout)
            budget.record("review", review_usage, reported_total=review_message.get("total_tokens"))
            turns.append(review_message["num_turns"])
            review_data.update(status="completed" if reviewed.returncode == 0 and not review_message["is_error"] and not review_message["denials"] else "failed",
                               usage=review_usage,
                               text=(review_message["text"] if review_message["parsed"] else reviewed.stdout)[-6000:])
        except (OSError, subprocess.TimeoutExpired) as exc:
            review_data["status"] = "error"
            budget.record("review", {})
            log_error(f"Specialist review did not complete: {exc}")
    failed = bool(result.returncode or message["is_error"] or denials
                  or review_data["status"] in ("failed", "error")
                  or (repair and repair_data["status"] != "passed")
                  or (token_budget is not None and (budget.blocked or budget.state() in ("exceeded", "usage_unavailable")))
                  or (check and (not checks or any(c["status"] != "passed" for c in checks))))
    telemetry = {"run_id": str(uuid.uuid4()), "review": review_data,
                 "runner_exit_code": int(failed), "context_route": context_info,
                 "token_budget": budget.report(),
                 "repair": repair_data, "usage_complete": budget.complete,
                 "attempt_usage": usage_records,
                 "task": task[:500], "summary": message["text"][:8000],
                 "kind": "reply" if resume else "task", "resumed_from": resume,
                 "session_id": session,
                 "permission_denials": list(dict.fromkeys(denials))[:20],
                 "total_tokens": budget.known if budget.complete else None,
                 "num_turns": sum(turns) if len(turns) == len(budget.calls) and all(t is not None for t in turns) else None,
                 "changed_files": paths[:100],
                 "timestamp": datetime.now(timezone.utc).isoformat(), "agent": agent,
                 "mode": classify_intent(task)["mode"], "duration_seconds": round(time.monotonic()-started, 2),
                 "agent_exit_code": result.returncode, "usage": combine_usage(usage_records),
                 "changed_files_count": len(paths), "checks": checks, "checks_requested": check}
    log_dir = root / ".ai-context"
    log_dir.mkdir(exist_ok=True)
    with (log_dir / "agent-usage.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(telemetry, ensure_ascii=False) + "\n")
    if _record_callback is not None:
        _record_callback(telemetry)
    print(json.dumps(telemetry, indent=2))
    if result.returncode or message["is_error"] or denials or review_data["status"] in ("failed", "error"):
        return 1
    if repair and repair_data["status"] != "passed":
        return 1
    if token_budget is not None and (budget.blocked or budget.state() in ("exceeded", "usage_unavailable")):
        log_error(f"Token budget status: {budget.state()}; inspect recorded usage and blocked stages.")
        return 1
    if check and (not checks or any(c["status"] != "passed" for c in checks)):
        log_error("No complete successful automated check set; inspect results.")
        return 1
    return 0
