"""Context Drift Detector: `ctxp drift` — deeper, standalone check
for stale/incorrect `.ai-context` content (referenced files that moved,
ownership patterns that match nothing, stale generated docs). `doctor`
does a shallow existence/freshness pass; this does the referential checks
doctor deliberately skips to stay fast."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path

from .common import ensure_dir, iter_source_files, log_info, timestamp
from .ownership import load_ownership_rules, match_rule
from .profiles import load_profiles

_STALE_DAYS = 7
_FILE_REF_RE = re.compile(r"`([\w./\-]+\.[a-zA-Z0-9]+)`")


def _referenced_files(text: str) -> list[str]:
    candidates = _FILE_REF_RE.findall(text)
    return [c for c in candidates if "/" in c or c.count(".") == 1]


def find_missing_referenced_files(root: Path) -> list[str]:
    ai_dir = root / ".ai-context"
    if not ai_dir.is_dir():
        return []
    missing: list[str] = []
    for md in ai_dir.rglob("*.md"):
        text = md.read_text(encoding="utf-8", errors="ignore")
        for ref in _referenced_files(text):
            if ref.startswith(".ai-context/") or ref.startswith("AGENTS.md") or ref.startswith("CLAUDE.md"):
                continue
            candidate = root / ref
            if not candidate.exists() and ref not in missing:
                missing.append(ref)
    return missing


def find_stale_files(root: Path) -> list[str]:
    stale: list[str] = []
    ai_dir = root / ".ai-context"

    impact = ai_dir / "latest-impact.md"
    if impact.is_file():
        age = datetime.now() - datetime.fromtimestamp(impact.stat().st_mtime)
        if age > timedelta(days=_STALE_DAYS):
            stale.append(f".ai-context/latest-impact.md older than {_STALE_DAYS} days")

    symbol_map = ai_dir / "symbol-map.md"
    if symbol_map.is_file():
        symbol_mtime = symbol_map.stat().st_mtime
        source_exts = {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".java"}
        newer_source = False
        for fp, _ in iter_source_files(root):
            if fp.suffix.lower() not in source_exts:
                continue
            try:
                if fp.stat().st_mtime > symbol_mtime:
                    newer_source = True
                    break
            except OSError:
                continue
        if newer_source:
            stale.append(".ai-context/symbol-map.md older than changed source files")
    return stale


def find_ownership_issues(root: Path) -> list[str]:
    issues: list[str] = []
    rules = load_ownership_rules(root)
    all_files = [rel for _, rel in iter_source_files(root)]
    for rule in rules:
        matched = any(match_rule(f, [rule]) for f in all_files)
        if not matched:
            issues.append(f"pattern `{rule.pattern}` currently matches no files")
    return issues


def find_profile_issues(root: Path) -> list[str]:
    issues: list[str] = []
    profiles = load_profiles(root)
    for name, profile in profiles.items():
        for ctx in profile.read:
            if not (root / ctx).exists():
                issues.append(f"profile `{name}` references missing file `{ctx}`")
    return issues


def render_drift_report(root: Path) -> str:
    missing = find_missing_referenced_files(root)
    stale = find_stale_files(root)
    ownership_issues = find_ownership_issues(root)
    profile_issues = find_profile_issues(root)

    status = "OK" if not (missing or stale or ownership_issues or profile_issues) else "Warning"

    missing_block = "\n".join(f"- `{m}`" for m in missing) or "(none)"
    stale_block = "\n".join(f"- {s}" for s in stale) or "(none)"
    ownership_block = "\n".join(f"- {o}" for o in ownership_issues) or "(none)"
    profile_block = "\n".join(f"- {p}" for p in profile_issues) or "(none)"

    recommendations = []
    if missing:
        recommendations.append("Update `.ai-context/*.md` references to moved/deleted files.")
    if stale:
        recommendations.append("Run `ctxp refresh --quick`" + (" and `ctxp symbols`" if any("symbol" in s for s in stale) else "."))
    if ownership_issues:
        recommendations.append("Review `.ai-context/ownership-map.yaml` for stale patterns.")
    if profile_issues:
        recommendations.append("Review `.ai-context/profiles.yaml` for missing context files.")
    rec_block = "\n".join(f"- {r}" for r in recommendations) or "- No action needed."

    return f"""# Context Drift Report

**Checked:** {timestamp()}

## Status
{status}

## Missing Referenced Files
{missing_block}

## Stale Files
{stale_block}

## Ownership Issues
{ownership_block}

## Profile Issues
{profile_block}

## Recommendations
{rec_block}
"""


def run_drift_command(root: Path) -> int:
    content = render_drift_report(root)
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    (ai_dir / "drift-report.md").write_text(content, encoding="utf-8")
    log_info("wrote: .ai-context/drift-report.md")
    print(content)
    return 0
