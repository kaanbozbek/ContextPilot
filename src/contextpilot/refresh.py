"""`ctxp refresh` — lightweight companion to bootstrap. Updates
.ai-context/latest-impact.md (and optionally reruns Graphify/Repomix)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .common import (
    OPTS,
    detect_repo_root,
    guard_against_dangerous_root,
    is_git_repo,
    load_project_config,
    log_info,
    log_ok,
    log_step,
    log_warn,
    update_latest_impact,
)
from .budget import run_budget_command
from .graphify import run_graphify_codeonly
from .integrations import generate_integration_map
from .ownership import ensure_ownership_map
from .profiles import ensure_profiles_file
from .repomix import run_repomix
from .runtime import generate_runtime_map


def run_refresh(start_dir: Path) -> int:
    root = detect_repo_root(start_dir)
    guard_against_dangerous_root(root)
    load_project_config(root)

    if not (root / ".ai-context").is_dir():
        log_warn(f".ai-context/ not found in {root}.")
        log_warn("Run `ctxp bootstrap` first to set up the context package.")

    log_step("ContextPilot Refresh")
    log_info(f"Project root: {root}")
    if OPTS.dry_run:
        log_info("Running in --dry-run mode: no files will be written or tools run.")

    log_step("Changed files (git diff --name-only)")
    if is_git_repo(root):
        result = subprocess.run(["git", "diff", "--name-only"], cwd=root, capture_output=True, text=True)
        if not OPTS.quiet:
            print(result.stdout.rstrip() or "(no changes)")
    else:
        log_info("Not a git repository — nothing to diff.")

    update_latest_impact(root)
    ensure_ownership_map(root)
    ensure_profiles_file(root)

    if OPTS.quick:
        log_info("--quick set: skipping Graphify, Repomix, runtime map, integration map, and token report.")
    else:
        run_graphify_codeonly(root)
        run_repomix(root)
        generate_runtime_map(root)
        generate_integration_map(root)
        run_budget_command(root)

    log_ok("Refresh complete.")
    return 0
