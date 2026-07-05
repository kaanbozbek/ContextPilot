"""Self-update: `ctxp update` — pulls the latest ContextPilot source from a
configured location (a local checkout or a git URL) and reinstalls.

Deliberately never auto-discovers a remote on its own: the source must be
passed via `--source` once (remembered for next time), via the
`CONTEXTPILOT_UPDATE_SOURCE` env var, or already remembered from a prior
run. This tool never reaches out to a URL the user hasn't explicitly
pointed it at."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import __version__
from .common import log_error, log_info, log_ok, log_warn, run

_CONFIG_DIR = Path.home() / ".contextpilot"
_SOURCE_FILE = _CONFIG_DIR / "update-source.txt"


def _remembered_source() -> str | None:
    if _SOURCE_FILE.is_file():
        text = _SOURCE_FILE.read_text(encoding="utf-8").strip()
        return text or None
    return None


def _remember_source(source: str) -> None:
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _SOURCE_FILE.write_text(source + "\n", encoding="utf-8")


def _resolve_source(explicit: str | None) -> str | None:
    if explicit:
        _remember_source(explicit)
        return explicit
    env = os.environ.get("CONTEXTPILOT_UPDATE_SOURCE")
    if env:
        return env
    return _remembered_source()


def _is_git_url(source: str) -> bool:
    return source.startswith(("http://", "https://", "git@", "git://"))


def run_update_command(source: str | None, check_only: bool) -> int:
    resolved = _resolve_source(source)
    if not resolved:
        log_error("No update source configured.")
        log_info("Run once with:  ctxp update --source /path/to/contextpilot   (a local checkout)")
        log_info("           or:  ctxp update --source https://github.com/<you>/contextpilot.git")
        log_info("Or set the CONTEXTPILOT_UPDATE_SOURCE environment variable.")
        log_info(f"Current version: {__version__}")
        return 1

    log_info(f"Current version: {__version__}")
    log_info(f"Update source:   {resolved}")

    if check_only:
        log_info("--check: not installing anything. Re-run without --check to actually update.")
        return 0

    if _is_git_url(resolved):
        cache_dir = _CONFIG_DIR / "src"
        cache_dir.mkdir(parents=True, exist_ok=True)
        repo_dir = cache_dir / "contextpilot"
        if repo_dir.is_dir():
            log_info(f"Pulling latest into {repo_dir} ...")
            result = run(["git", "pull", "--ff-only"], cwd=repo_dir)
        else:
            log_info(f"Cloning {resolved} into {repo_dir} ...")
            result = run(["git", "clone", resolved, str(repo_dir)])
        if result.returncode != 0:
            log_error(f"git operation failed:\n{result.stderr.strip()}")
            return 1
        install_target = str(repo_dir)
    else:
        source_path = Path(resolved).expanduser()
        if not source_path.is_dir():
            log_error(f"Source path does not exist: {source_path}")
            return 1
        if (source_path / ".git").is_dir():
            log_info(f"Pulling latest in {source_path} ...")
            result = run(["git", "pull", "--ff-only"], cwd=source_path)
            if result.returncode != 0:
                log_warn(f"git pull failed or no tracking branch (continuing with local files as-is):\n{result.stderr.strip()}")
        install_target = str(source_path)

    log_info(f"Reinstalling from {install_target} ...")
    pip_result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--upgrade", "--no-deps", install_target],
        capture_output=True, text=True,
    )
    if pip_result.returncode != 0:
        log_error(f"pip install failed:\n{pip_result.stderr.strip()}")
        return 1

    log_ok("Update complete. Run `ctxp --version` to confirm the new version.")
    return 0
