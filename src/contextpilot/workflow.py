"""Explicit sequential DAG execution with persisted, guarded checkpoints.

Each node delegates to the existing agent runner. A workflow is deliberately
not an autonomous planner, a parallel shared-worktree executor, or a sandbox.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from .orchestrator import run_agent

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
MAX_NODES = 30


def _valid_id(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def validate_workflow(spec: dict) -> list[dict]:
    if not isinstance(spec, dict) or not _valid_id(spec.get("id")):
        raise ValueError("Workflow needs an id of 1–64 letters, digits, underscores or hyphens.")
    if set(spec) - {"id", "nodes", "token_budget"}:
        raise ValueError("Unknown workflow fields.")
    budget = spec.get("token_budget")
    if budget is not None and (type(budget) is not int or budget <= 0):
        raise ValueError("Workflow token_budget must be a positive integer.")
    nodes = spec.get("nodes")
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= MAX_NODES:
        raise ValueError("Workflow needs 1–30 nodes.")
    by_id = {}
    for node in nodes:
        if not isinstance(node, dict) or not _valid_id(node.get("id")) or node["id"] in by_id:
            raise ValueError("Node ids must be valid and unique.")
        if set(node) - {"id", "task", "agent", "depends_on", "check", "repair", "review"}:
            raise ValueError("Unknown node fields.")
        if not isinstance(node.get("task"), str) or not node["task"].strip() or len(node["task"]) > 20000:
            raise ValueError("Each node needs a non-empty task of at most 20,000 characters.")
        if node.get("agent") not in ("claude", "codex"):
            raise ValueError("Each node must select claude or codex.")
        deps = node.get("depends_on", [])
        if not isinstance(deps, list) or any(not _valid_id(d) for d in deps) or len(set(deps)) != len(deps):
            raise ValueError("Dependencies must be unique node ids.")
        if any(type(node.get(k, False)) is not bool for k in ("check", "review")):
            raise ValueError("check and review must be booleans.")
        if type(node.get("repair", 0)) is not int or not 0 <= node.get("repair", 0) <= 3:
            raise ValueError("repair must be an integer from 0 to 3.")
        by_id[node["id"]] = node
    if any(d not in by_id for n in nodes for d in n.get("depends_on", [])):
        raise ValueError("Unknown dependency.")
    order = []
    completed = set()
    while len(order) < len(nodes):
        ready = [n for n in nodes if n["id"] not in completed
                 and set(n.get("depends_on", [])) <= completed]
        if not ready:
            raise ValueError("Workflow contains a cycle.")
        for n in ready:
            order.append(n)
            completed.add(n["id"])
    return order


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=root, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=60)
    if result.returncode:
        raise ValueError("Git command failed: " + args[0])
    return result.stdout


def worktree_fingerprint(root: Path) -> str:
    """Track HEAD, index, tracked edits and nonignored untracked contents.

    Generated .ai-context state is excluded. Ignored files are not covered.
    """
    h = hashlib.sha256()
    h.update(_git(root, "rev-parse", "HEAD"))
    for args in (("diff", "--binary", "HEAD"), ("diff", "--cached", "--binary", "HEAD")):
        h.update(_git(root, *args, "--", ".", ":(exclude).ai-context/**"))
    names = _git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0")
    for raw in sorted(names):
        if not raw or raw.startswith(b".ai-context/"):
            continue
        path = root / os.fsdecode(raw)
        h.update(raw + b"\0")
        if path.is_symlink():
            h.update(b"symlink:" + os.fsencode(os.readlink(path)))
        elif path.is_file() and path.resolve().is_relative_to(root.resolve()):
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    h.update(chunk)
        else:
            raise ValueError("Unsupported untracked path in workflow worktree.")
        h.update(b"\0")
    return h.hexdigest()


def _save(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    if path.is_symlink() or tmp.is_symlink():
        raise ValueError("Refusing symlink checkpoint.")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def execute_workflow(root: Path, spec: dict, execute: bool = False, resume: bool = False,
                     retry_failed: bool = False, runner=None) -> tuple[int, dict]:
    order = validate_workflow(spec)
    if not execute:
        if resume or retry_failed:
            raise ValueError("Resume/retry requires --execute.")
        return 0, {"id": spec["id"], "order": [n["id"] for n in order],
                   "agents": [n["agent"] for n in order], "status": "prepared"}
    if retry_failed and not resume:
        raise ValueError("--retry-failed requires --resume.")
    runner = runner or run_agent
    root = root.resolve()
    folder = root / ".ai-context"
    state_dir = folder / "workflows"
    if folder.is_symlink() or state_dir.is_symlink():
        raise ValueError("Refusing symlink workflow directory.")
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / (spec["id"] + ".json")
    lock = state_dir / "execution.lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError("Workflow lock exists. Check for active processes before removing a stale lock.") from None
    try:
        if path.is_symlink():
            raise ValueError("Refusing symlink checkpoint.")
        digest = hashlib.sha256(json.dumps(spec, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        fingerprint = worktree_fingerprint(root)
        if resume:
            if not path.is_file():
                raise ValueError("Checkpoint not found.")
            state = json.loads(path.read_text(encoding="utf-8"))
            if state.get("spec_hash") != digest or state.get("fingerprint") != fingerprint:
                raise ValueError("Workflow spec or working tree changed since checkpoint.")
            if state["status"] == "running":
                raise ValueError("Interrupted in-flight node has uncertain effects. Review manually; do not auto-replay.")
            if state["status"] == "failed" and not retry_failed:
                raise ValueError("Failed node requires explicit --retry-failed.")
        else:
            if path.exists():
                raise ValueError("Checkpoint already exists. Use --resume or a new workflow id.")
            from .orchestrator import changed_paths
            if changed_paths(root):
                raise ValueError("Start a workflow with a clean Git working tree.")
            state = {"id": spec["id"], "spec_hash": digest, "fingerprint": fingerprint,
                     "status": "prepared", "nodes": {}, "known_tokens": 0, "usage_complete": True}
            _save(path, state)
        limit = spec.get("token_budget")
        for node in order:
            ident = node["id"]
            prior = state["nodes"].get(ident, {})
            if prior.get("status") == "passed":
                continue
            if not all(state["nodes"].get(d, {}).get("status") == "passed" for d in node.get("depends_on", [])):
                raise ValueError("Dependency checkpoint is not successful.")
            if limit is not None and (not state["usage_complete"] or state["known_tokens"] >= limit):
                state["status"] = "budget_blocked"
                _save(path, state)
                return 1, state
            if worktree_fingerprint(root) != state["fingerprint"]:
                raise ValueError("Working tree changed between nodes.")
            remaining = None if limit is None else limit - state["known_tokens"]
            entry = {"status": "running", "attempt": prior.get("attempt", 0) + 1,
                     "agent": node["agent"]}
            state["nodes"][ident] = entry
            state["status"] = "running"
            _save(path, state)
            records = []
            task = node["task"]
            if node.get("depends_on"):
                task += "\n\nWorkflow prerequisites completed: " + ", ".join(node["depends_on"]) + ". Inspect their actual changes when relevant."
            code = runner(root, task, node["agent"], True, node.get("check", True),
                          review=node.get("review", False), repair=node.get("repair", 0),
                          token_budget=remaining, _workflow=True, _record_callback=records.append)
            report = (records[-1].get("token_budget") or {}) if records else {}
            known = report.get("known_tokens", 0)
            complete = report.get("complete") is True
            state["known_tokens"] += known
            state["usage_complete"] = state["usage_complete"] and complete
            entry.update(status="passed" if code == 0 else "failed", exit_code=code,
                         run_id=records[-1].get("run_id") if records else None,
                         known_tokens=known, usage_complete=complete)
            state["fingerprint"] = worktree_fingerprint(root)
            state["status"] = "prepared" if code == 0 else "failed"
            _save(path, state)
            if code:
                return 1, state
        state["status"] = "passed"
        _save(path, state)
        return 0, state
    finally:
        lock.rmdir()
