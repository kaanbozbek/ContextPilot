"""Token budget estimator: `ctxp budget` + .ai-context/token-report.md.

Distinct from the existing `ctxp tokens` command (tokens.py), which
compares whole-repo-vs-Repomix-vs-.ai-context. This one is prune-oriented:
which specific context/changed files are eating the budget right now."""
from __future__ import annotations

from pathlib import Path

from .common import OPTS, detect_repo_root, ensure_dir, is_git_repo, log_info, log_warn, run, timestamp
from .tokens import estimate_tokens

_LARGE_CONTEXT_TOKEN_WARN = 3000  # ~150 dense markdown lines


def _iter_context_files(root: Path):
    ai_dir = root / ".ai-context"
    if not ai_dir.is_dir():
        return
    yield from sorted(p for p in ai_dir.rglob("*.md") if p.is_file())


def _changed_files(root: Path) -> list[str]:
    if not is_git_repo(root):
        return []
    return [l for l in run(["git", "diff", "--name-only"], cwd=root).stdout.splitlines() if l.strip()]


def compute_budget_report(root: Path) -> dict:
    context_files: list[tuple[str, int]] = []
    total_tokens = 0
    for p in _iter_context_files(root):
        tok = estimate_tokens(p.read_text(encoding="utf-8", errors="ignore"))
        total_tokens += tok
        context_files.append((str(p.relative_to(root)), tok))
    context_files.sort(key=lambda kv: kv[1], reverse=True)

    changed_sizes: list[tuple[str, int]] = []
    for rel in _changed_files(root):
        fp = root / rel
        if fp.is_file():
            try:
                changed_sizes.append((rel, estimate_tokens(fp.read_text(encoding="utf-8", errors="ignore"))))
            except OSError:
                continue
    changed_sizes.sort(key=lambda kv: kv[1], reverse=True)

    warnings = [
        f"`{rel}` is large (~{tok:,} tokens) — consider trimming or splitting."
        for rel, tok in context_files if tok > _LARGE_CONTEXT_TOKEN_WARN
    ]

    return {"total_tokens": total_tokens, "context_files": context_files, "changed_files": changed_sizes, "warnings": warnings}


def render_token_report(report: dict, root: Path | None = None) -> str:
    largest_ctx = "\n".join(f"- `{rel}` — ~{tok:,} tokens" for rel, tok in report["context_files"][:10]) or "(none)"
    largest_changed = "\n".join(f"- `{rel}` — ~{tok:,} tokens" for rel, tok in report["changed_files"][:10]) or "(no changed files, or not a git repo)"
    warnings = "\n".join(f"- {w}" for w in report["warnings"]) or "(none)"
    symbol_map_line = ""
    if root is not None:
        available = (root / ".ai-context" / "symbol-map.md").is_file()
        symbol_map_line = f"\n## Symbol Map\n{'Available — see `.ai-context/symbol-map.md`.' if available else 'Not generated yet — run `ctxp symbols`.'}\n"
    return f"""# Token Report

## Timestamp
{timestamp()}

## Estimated Context Token Usage
~{report['total_tokens']:,} tokens across all `.ai-context/*.md` files.

## Largest Context Files
{largest_ctx}

## Largest Changed Files
{largest_changed}

## Warnings
{warnings}
{symbol_map_line}
## Recommendations
- Use `.ai-context/latest-impact.md` and `.ai-context/current-task.md` first.
- Use module context before reading full source.
- Avoid generated/build/dependency files.
"""


def run_budget_command(start_dir: Path) -> int:
    root = detect_repo_root(start_dir)
    if not (root / ".ai-context").is_dir():
        log_warn(f".ai-context/ not found in {root}. Run `ctxp bootstrap` first.")
        return 1

    report = compute_budget_report(root)
    content = render_token_report(report, root)

    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    if OPTS.dry_run:
        log_info("[dry-run] would write: .ai-context/token-report.md")
    else:
        (ai_dir / "token-report.md").write_text(content, encoding="utf-8")
        log_info("wrote: .ai-context/token-report.md")

    if not OPTS.quiet:
        print(content)
    return 0
