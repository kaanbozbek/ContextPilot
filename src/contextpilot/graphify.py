"""Graphify integration.

Graphify classifies files into code / docs / papers / images, and any
doc/paper/image files trigger a prompt for an LLM API key (for semantic
extraction). Config/data/markup files (.json, .yml, .md, .html, ...) get
swept into "docs" even in an otherwise pure-code repo, so a plain `graphify .`
run in a typical project ends up asking for a key it doesn't actually need.

The fix: copy only real source-code files into a scratch temp directory,
run Graphify there — where nothing looks like a doc — then move the
resulting graphify-out/ back into the project. Any previous graphify-out/
is preserved as a timestamped backup, never deleted.

This copy step is done with plain Python (shutil/os.walk) rather than
shelling out to rsync, so there's one less external tool this needs.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import (
    OPTS,
    DEFAULT_CODE_EXTENSIONS,
    _SKIP_DIR_NAMES,
    command_exists,
    log_info,
    log_ok,
    log_step,
    log_warn,
    run,
    timestamp_compact,
)


def install_graphify_if_missing() -> bool:
    """Returns True if graphify is available after this call (already
    installed, or freshly installed)."""
    if command_exists("graphify"):
        log_info("Graphify already installed.")
        return True
    if OPTS.no_install:
        log_warn("Graphify not found and installation is disabled (--no-install). Continuing without it.")
        return False
    if OPTS.dry_run:
        log_info("[dry-run] would attempt to install Graphify (uv tool install > pipx install > pip install --user).")
        return False

    log_step("Graphify not found — attempting installation")
    installed = False
    try:
        if command_exists("uv"):
            log_info("Trying: uv tool install graphifyy")
            installed = run(["uv", "tool", "install", "graphifyy"]).returncode == 0
        elif command_exists("pipx"):
            log_info("Trying: pipx install graphifyy")
            installed = run(["pipx", "install", "graphifyy"]).returncode == 0
        elif command_exists("python3") or command_exists("python"):
            py = "python3" if command_exists("python3") else "python"
            log_info(f"Trying: {py} -m pip install --user graphifyy")
            installed = run([py, "-m", "pip", "install", "--user", "graphifyy"]).returncode == 0
        else:
            log_warn("No installer available for Graphify (need uv, pipx, or python+pip). Continuing without it.")
            return False
    except OSError as exc:
        log_warn(f"Graphify install attempt failed to run: {exc}")
        return False

    if installed and command_exists("graphify"):
        log_ok("Graphify installed successfully.")
        return True
    log_warn("Graphify could not be installed or is not on PATH after installation. Continuing without it.")
    return False


def _build_code_only_copy(root: Path, dest: Path) -> int:
    """Copy only whitelisted source-code files from root into dest,
    preserving relative paths, skipping ignored directories. Returns the
    number of files copied."""
    extensions = OPTS.graphify_code_extensions or DEFAULT_CODE_EXTENSIONS
    ext_set = {e.lstrip(".").lower() for e in extensions}
    count = 0

    import os
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES]
        rel_dir = Path(dirpath).relative_to(root)
        for fn in filenames:
            suffix = Path(fn).suffix.lstrip(".").lower()
            if suffix not in ext_set:
                continue
            src_file = Path(dirpath) / fn
            dest_file = dest / rel_dir / fn
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(src_file, dest_file)
                count += 1
            except OSError:
                continue
    return count


def run_graphify_codeonly(root: Path) -> None:
    if OPTS.no_graphify:
        log_info("Skipping Graphify (--no-graphify).")
        return
    if not command_exists("graphify"):
        log_warn("Graphify is not available on PATH. Skipping dependency-graph generation.")
        return
    if OPTS.dry_run:
        log_info("[dry-run] would build a code-only copy of the repo and run: graphify . --no-viz")
        return

    log_step("Running Graphify (code-only copy — avoids the LLM API key prompt)")

    tmp_dir = Path(tempfile.mkdtemp(prefix="ctxp-graphify."))
    try:
        file_count = _build_code_only_copy(root, tmp_dir)
        log_info(f"Code-only copy: {file_count} file(s) at {tmp_dir}")

        try:
            result = subprocess.run(
                ["graphify", ".", "--no-viz"], cwd=tmp_dir,
                capture_output=OPTS.quiet, text=OPTS.quiet,
            )
        except OSError as exc:
            log_warn(f"Graphify failed to run: {exc}")
            return

        if result.returncode == 0:
            log_ok("Graphify completed (code-only, no API key needed).")
        else:
            log_warn("Graphify exited with an error even in code-only mode. Continuing.")

        src_out = tmp_dir / "graphify-out"
        if src_out.is_dir():
            dest_out = root / "graphify-out"
            if dest_out.is_dir() and not OPTS.dry_run:
                backup = root / f"graphify-out.bak.{timestamp_compact()}"
                shutil.move(str(dest_out), str(backup))
                log_info(f"Previous graphify-out/ preserved as {backup.name}/")
            shutil.move(str(src_out), str(dest_out))
            log_ok("Graphify output installed at graphify-out/")
        else:
            log_warn("Graphify did not produce a graphify-out/ directory in the code-only copy.")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
