"""`ctxp task "<description>" [--profile NAME]` — generates
.ai-context/current-task.md: a profile-scoped starting point for an agent
about to work on a specific task. Also backs the run-log helper (agent run
history under .ai-context/runs/)."""
from __future__ import annotations

from pathlib import Path

from .common import OPTS, detect_repo_root, ensure_dir, is_git_repo, log_info, run, timestamp, timestamp_compact
from .impact import suggest_search_terms
from .profiles import get_profile

_AVOID_DEFAULTS = ["node_modules/", "dist/", "build/", "coverage/", "lock files", "logs", "generated files"]


def render_current_task(task: str, profile_name: str, root: Path) -> str:
    from .intent import classify_intent
    from .ranking import rank_files
    from .adaptive import context_budget
    intent = classify_intent(task)
    budget = context_budget(task)
    profile = get_profile(root, intent['profile'] if profile_name == 'auto' else profile_name)
    relevant = '\n'.join(f'- `{p}`' for p in rank_files(root, task, limit=budget.max_files)) or '(no ranked matches; targeted search required)'
    reads = "\n".join(f"- `{f}`" for f in profile.read) or "(none configured — see `.ai-context/profiles.yaml`)"
    avoid = "\n".join(f"- {a}" for a in (profile.avoid or _AVOID_DEFAULTS))
    searches = "\n".join(f"- `{t}`" for t in suggest_search_terms(task)) or "(none)"

    return f"""# Current Task

## Task
{task}

## Timestamp
{timestamp()}

## Selected Profile
{profile.name}

## Recommended First Reads
{reads}

## Likely Relevant Files
{relevant}

## Routing Hint
{budget.mode} — {budget.reason} (heuristic; initial bundle target ~{budget.target_tokens} estimated tokens)

## Acceptance Checks
- Implement only the requested change; preserve unrelated behavior.
- Verify the diff and run relevant checks.

## Suggested Searches
{searches}

## Avoid Reading
{avoid}

## Instructions For AI Agents
1. Read this file first.
2. Then read only recommended context files.
3. Use targeted search.
4. Read full source files only when necessary.
"""


def run_task_command(start_dir: Path, task: str, profile_name: str) -> int:
    root = detect_repo_root(start_dir)
    content = render_current_task(task, profile_name, root)
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    if OPTS.dry_run:
        log_info("[dry-run] would write: .ai-context/current-task.md")
    else:
        (ai_dir / "current-task.md").write_text(content, encoding="utf-8")
        log_info("wrote: .ai-context/current-task.md")
    print(content)
    return 0


def run_run_log_command(start_dir: Path, task: str) -> int:
    root = detect_repo_root(start_dir)
    ai_dir = root / ".ai-context"
    runs_dir = ai_dir / "runs"
    ensure_dir(runs_dir)

    branch, changed = "n/a", "(none — not a git repo)"
    if is_git_repo(root):
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root).stdout.strip() or "n/a"
        changed = run(["git", "diff", "--name-only"], cwd=root).stdout.strip() or "(none)"

    profile = get_profile(root, "default")
    suggested = "\n".join(f"- `{f}`" for f in profile.read) or "(none)"

    content = f"""# Agent Run

## Timestamp
{timestamp()}

## Task
{task}

## Branch
{branch}

## Changed Files At Start
```
{changed}
```

## Suggested Context
{suggested}

## Notes
Keep this file short. Add outcome manually after the task.
"""
    fname = f"run-{timestamp_compact()}.md"
    if OPTS.dry_run:
        log_info(f"[dry-run] would write: .ai-context/runs/{fname}")
    else:
        (runs_dir / fname).write_text(content, encoding="utf-8")
        log_info(f"wrote: .ai-context/runs/{fname}")
    return 0
