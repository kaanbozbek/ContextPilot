"""`ctxp doctor` — read-only health checks for the .ai-context
package and surrounding project config. No `--fix` yet (v2 scope)."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .common import command_exists, detect_repo_root, is_git_repo, log_info

_REQUIRED_CONTEXT_FILES = ["00_PROJECT_OVERVIEW.md", "01_ARCHITECTURE.md", "02_MODULE_MAP.md", "03_API_MAP.md", "04_INFRA_MAP.md"]
_V2_CONTEXT_FILES = ["07_INTEGRATIONS.md", "08_RUNTIME_MAP.md", "ownership-map.yaml", "profiles.yaml", "command-policy.md", "errors.md"]
_STALE_IMPACT_DAYS = 7
_LARGE_FILE_LINES = 300


def run_doctor(start_dir: Path) -> int:
    root = detect_repo_root(start_dir)
    ai_dir = root / ".ai-context"
    results: list[tuple[str, str]] = []

    results.append(("ERROR" if not ai_dir.is_dir() else "OK", ".ai-context/ exists"))
    results.append(("WARNING" if not (root / "AGENTS.md").is_file() else "OK", "AGENTS.md exists"))
    results.append(("WARNING" if not (root / "CLAUDE.md").is_file() else "OK", "CLAUDE.md exists"))

    for name in _REQUIRED_CONTEXT_FILES + _V2_CONTEXT_FILES:
        results.append(("WARNING" if not (ai_dir / name).is_file() else "OK", f".ai-context/{name} exists"))

    impact = ai_dir / "latest-impact.md"
    if impact.is_file():
        age = datetime.now() - datetime.fromtimestamp(impact.stat().st_mtime)
        fresh = age <= timedelta(days=_STALE_IMPACT_DAYS)
        results.append(("WARNING" if not fresh else "OK", f"latest-impact.md is fresh (age: {age.days}d, limit: {_STALE_IMPACT_DAYS}d)"))
    else:
        results.append(("WARNING", "latest-impact.md exists"))

    if ai_dir.is_dir():
        for p in ai_dir.rglob("*.md"):
            lines = len(p.read_text(encoding="utf-8", errors="ignore").splitlines())
            if lines > _LARGE_FILE_LINES:
                results.append(("WARNING", f"{p.relative_to(root)} is large ({lines} lines) — consider `ctxp prune --dry-run`"))

    results.append(("WARNING" if not command_exists("graphify") else "OK", "Graphify CLI available"))
    results.append(("WARNING" if not command_exists("npx") else "OK", "npx (Repomix) available"))
    results.append(("ERROR" if not is_git_repo(root) else "OK", "project is a git repository"))

    drift_report = ai_dir / "drift-report.md"
    if drift_report.is_file():
        drift_text = drift_report.read_text(encoding="utf-8", errors="ignore")
        drift_ok = "## Status\nOK" in drift_text
        results.append(("OK" if drift_ok else "WARNING",
                         "no drift detected (see .ai-context/drift-report.md)" if drift_ok
                         else "drift detected — run `ctxp drift` for details"))
    else:
        results.append(("WARNING", "no drift-report.md yet — run `ctxp drift` for a deeper check"))

    print(f"Project: {root}\n")
    has_error = False
    for level, message in results:
        tag = {"OK": "[ OK  ]", "WARNING": "[WARN ]", "ERROR": "[ERROR]"}[level]
        if level == "ERROR":
            has_error = True
        print(f"{tag} {message}")

    print()
    if has_error:
        log_info("One or more required items are missing. Run `ctxp bootstrap` to fix most of these.")
    else:
        log_info("No blocking errors. Warnings are safe to leave, or fixed by `ctxp bootstrap` / `ctxp refresh`.")
    return 1 if has_error else 0
