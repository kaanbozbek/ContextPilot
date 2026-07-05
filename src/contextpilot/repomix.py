"""Repomix integration — packs the repo into a single compressed, LLM-
friendly file, respecting .repomixignore automatically."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .common import OPTS, command_exists, ensure_dir, log_info, log_ok, log_step, log_warn


def run_repomix(root: Path) -> bool:
    """Returns True if Repomix was attempted (not necessarily successful)."""
    if OPTS.no_repomix:
        log_info("Skipping Repomix (--no-repomix).")
        return False
    if not command_exists("npx"):
        log_warn("npx (Node.js) not found. Skipping Repomix — install Node.js to enable it.")
        return False

    log_step("Running Repomix")
    ensure_dir(root / ".ai-context")
    if OPTS.dry_run:
        extra = " ".join(OPTS.repomix_extra_args)
        log_info(f"[dry-run] would run: npx repomix@latest --compress -o .ai-context/repomix-output.xml {extra}".strip())
        return True

    cmd = ["npx", "repomix@latest", "--compress", "-o", ".ai-context/repomix-output.xml", *OPTS.repomix_extra_args]
    try:
        result = subprocess.run(cmd, cwd=root, capture_output=OPTS.quiet, text=OPTS.quiet)
    except OSError as exc:
        log_warn(f"Repomix failed to run: {exc}")
        return True

    if result.returncode == 0:
        log_ok("Repomix completed -> .ai-context/repomix-output.xml")
    else:
        log_warn("Repomix failed. Continuing without a fresh packed context file.")
    return True
