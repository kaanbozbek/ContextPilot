"""Auto context pruning: `ctxp prune` — flags oversized/stale generated
context, and (opt-in via `--apply`) cleans up backup sprawl.

Two distinct things get pruned:
  - Oversized/stale `.ai-context/*.md` content — reported only, never
    auto-edited (that content is meaningful, not disposable).
  - Backup artifacts — `AGENTS.md.bak.<ts>`, `CLAUDE.md.bak.<ts>`,
    `graphify-out.bak.<ts>/`, `*.bak.<ts>.*` under `.ai-context/` — these
    are pure, disposable duplicates created by `backup_file()` on every
    `--force`/managed-block update. Nothing else ever reads them, so
    `--apply` is safe to actually delete beyond a keep-count."""
from __future__ import annotations

import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from .common import detect_repo_root, log_info, log_ok, timestamp

_LINE_WARN_THRESHOLD = 150
_STALE_IMPACT_DAYS = 7
_DEFAULT_KEEP = 2

# Matches "<name>.bak.20260705-114406" for both files and directories,
# capturing the family name (everything before ".bak.") and the compact
# timestamp (for sorting newest-first).
_BACKUP_RE = re.compile(r"^(?P<family>.+)\.bak\.(?P<ts>\d{8}-\d{6})(?P<suffix>.*)$")


def _duplicate_headings(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            counts[stripped] = counts.get(stripped, 0) + 1
    return {h: c for h, c in counts.items() if c > 1}


def find_prune_candidates(root: Path) -> list[str]:
    ai_dir = root / ".ai-context"
    if not ai_dir.is_dir():
        return ["No .ai-context/ directory found — run `ctxp bootstrap` first."]

    findings: list[str] = []
    for p in sorted(ai_dir.rglob("*.md")):
        text = p.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        rel = p.relative_to(root)
        if len(lines) > _LINE_WARN_THRESHOLD:
            findings.append(f"`{rel}` has {len(lines)} lines (over {_LINE_WARN_THRESHOLD}) — consider splitting or trimming.")
        for heading, count in _duplicate_headings(text).items():
            findings.append(f"`{rel}` repeats heading `{heading}` {count} times — likely duplicated content.")
        managed_blocks = text.count("<!-- ctxp:begin:")
        if managed_blocks > 3:
            findings.append(f"`{rel}` has {managed_blocks} managed sections — review for redundancy.")

    impact = ai_dir / "latest-impact.md"
    if impact.is_file():
        age = datetime.now() - datetime.fromtimestamp(impact.stat().st_mtime)
        if age > timedelta(days=_STALE_IMPACT_DAYS):
            findings.append(f"`latest-impact.md` is {age.days} day(s) old — run `ctxp refresh`.")

    return findings


def find_backup_families(root: Path) -> dict[str, list[Path]]:
    """Group every `*.bak.<timestamp>[...]` file/dir at the repo root and
    under `.ai-context/` by its family name, newest-first."""
    families: dict[str, list[Path]] = {}
    search_dirs = [root, root / ".ai-context"]
    for d in search_dirs:
        if not d.is_dir():
            continue
        for entry in d.iterdir():
            m = _BACKUP_RE.match(entry.name)
            if not m:
                continue
            family = str((d / m.group("family")).relative_to(root))
            families.setdefault(family, []).append(entry)

    for family, entries in families.items():
        entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return families


def _dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def render_backup_report(families: dict[str, list[Path]], keep: int) -> tuple[list[str], list[Path]]:
    """Returns (report lines, paths that would be/were removed)."""
    lines: list[str] = []
    to_remove: list[Path] = []
    for family, entries in sorted(families.items()):
        extra = entries[keep:]
        total_bytes = sum(_dir_size(e) for e in entries)
        lines.append(f"- `{family}`: {len(entries)} backup(s), ~{total_bytes / 1_048_576:.1f} MB total"
                      f" — keeping {min(keep, len(entries))} most recent, {len(extra)} removable")
        to_remove.extend(extra)
    return lines, to_remove


def run_prune_command(start_dir: Path, dry_run: bool, apply: bool, keep: int) -> int:
    root = detect_repo_root(start_dir)
    findings = find_prune_candidates(root)
    families = find_backup_families(root)
    backup_lines, removable = render_backup_report(families, keep)

    print(f"# Prune Report ({timestamp()})\n")
    print("## Context File Findings")
    for f in findings or ["(none)"]:
        print(f"- {f}")

    print("\n## Backup Sprawl")
    for line in backup_lines or ["(no *.bak.* files/dirs found)"]:
        print(line)

    if apply and removable:
        freed = sum(_dir_size(p) for p in removable)
        if dry_run:
            print(f"\n[dry-run] would remove {len(removable)} backup(s), freeing ~{freed / 1_048_576:.1f} MB.")
        else:
            for p in removable:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
            log_ok(f"removed {len(removable)} backup(s), freed ~{freed / 1_048_576:.1f} MB.")
    elif not apply and removable:
        print(f"\nRun `ctxp prune --apply` to delete the {len(removable)} removable backup(s) above "
              f"(keeps the most recent {keep} per family). Backups are pure duplicates — nothing else reads them.")
    else:
        log_info("Note: `ctxp prune` without --apply is read-only.")
    return 0
