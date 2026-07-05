"""`ctxp pr-summary` — conservative PR/commit summary draft. Never
claims tests passed; that's always left as an explicit TODO (v2 doesn't
parse test-runner logs)."""
from __future__ import annotations

from pathlib import Path

from .common import OPTS, detect_repo_root, ensure_dir, is_git_repo, log_warn, run, log_info
from .impact import classify_changed_files, likely_impacted_files


def run_pr_summary(start_dir: Path) -> int:
    root = detect_repo_root(start_dir)
    if not is_git_repo(root):
        log_warn("Not a git repository — cannot generate a PR summary.")
        return 1

    changed = [l for l in run(["git", "diff", "--name-only"], cwd=root).stdout.splitlines() if l.strip()]
    staged = [l for l in run(["git", "diff", "--cached", "--name-only"], cwd=root).stdout.splitlines() if l.strip()]
    all_files = sorted(set(changed) | set(staged))
    diff_stat = run(["git", "diff", "--stat"], cwd=root).stdout.strip() or "(no unstaged changes)"

    classification = classify_changed_files(all_files, root)
    impacted = likely_impacted_files(all_files)

    task_note_path = root / ".ai-context" / "current-task.md"
    task_section = ""
    if task_note_path.is_file():
        task_section = "\n## Task Context\nSee `.ai-context/current-task.md` for the task this change was built from.\n"

    changed_block = "\n".join(f"- `{f}`" for f in all_files) or "(no changes detected)"
    impact_block = "\n".join(f"- **{kind}**: {', '.join(files)}" for kind, files in classification.items()) or "(none classified)"
    if impacted:
        impact_block += "\n\nLikely also worth reviewing:\n" + "\n".join(f"- `{f}`" for f in impacted)

    content = f"""# PR Summary Draft

## Summary
- TODO: Review generated summary.
{task_section}
## Changed Files
{changed_block}

```
{diff_stat}
```

## Impact
{impact_block}

## Tests
- TODO: Add tests run.

## Risks
- TODO: Call out anything risky (migrations, breaking API changes, config changes).

## Rollback Notes
- TODO: How to revert this change if needed.
"""

    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    if OPTS.dry_run:
        log_info("[dry-run] would write: .ai-context/pr-summary.md")
    else:
        (ai_dir / "pr-summary.md").write_text(content, encoding="utf-8")
        log_info("wrote: .ai-context/pr-summary.md")

    print(content)
    return 0
