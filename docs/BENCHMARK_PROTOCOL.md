# Independent agent benchmark (three arms)

Do not confuse initial context size with model token usage. The existing CLI benchmark is a two-arm exploratory comparison; this protocol is for independent chat or API agent sessions, without requiring Codex CLI.

## Arms
- A: native repository tools only, no ContextPilot instructions, generated context or MCP.
- B: native tools plus optional ContextPilot retrieval, with the lightweight policy; no preloaded bundle.
- C: same as B, plus one preloaded task-specific bundle. No forced reviewer or repair.

Pin the repository commit, model version, effort, tools, task text, time limit, permission rules and acceptance checks. Make independent copies from the same commit; preserve project-specific instructions. Isolate sessions, caches and global configuration as far as possible; record any leakage or unavailable measurements. Rotate A/B/C order and repeat at least five times per task. Do not show the acceptance implementation or expected file list to the agent.

## Suggested tasks on ContextPilot
1. Fix zero-token benchmark division in summarize_benchmark; verify positive paired samples still produce the same result and zero/invalid samples cannot crash.
2. Preserve unrelated user instructions during ContextPilot policy removal; verify marked-block removal and preservation of adjacent headings, including a user rule mentioning ContextPilot.
3. Add a bounded context expansion pagination regression test; verify offset, limit and exclusion semantics using a temporary repository.
4. Explain how cached input tokens differ between Codex and Claude telemetry, with source-line evidence. No code changes allowed.

Freeze separate acceptance fixtures before running the tasks. Run the same independent checks after each trial; record exact exit status and changed paths. For explanation tasks use a prewritten, blinded rubric. Include failed and incomplete runs in success-rate denominators.

## Measurements
Record for each task/repetition/arm: model and effort, commit, provider-reported uncached input, cache creation/read, output, cost if available, tool calls, unique source files read, time, index preparation and update time, acceptance pass/fail, regressions and raw evidence. Unknown values are null, never zero. Separate preparation from execution and include initial injected prompt overhead; report cold and amortized costs separately.

Compare paired successful trials with complete measurements; also report all-trial success rates, failures, sample counts and uncertainty. Do not claim savings when quality regresses or actual token measurements are absent. A same-session simulation, offline retrieval test, or source-size calculation cannot establish causal end-to-end model savings.

## External fix-commit retrieval benchmark

The benchmarks above use ContextPilot's own source and author-written tasks. `benchmarks/external_fix_commits.py` checks retrieval on other projects instead: 100 real fix commits from 10 public Python repositories, frozen in `benchmarks/data/external_fix_commits.json`. They were selected mechanically, not hand-picked; the file records the selection rule. Each prompt is the commit subject, the targets are the Python source files the fix changed, and the search runs on the parent commit. The baseline is targeted `git grep`: definitions of named symbols first, then files ranked by how many distinct prompt terms they contain.

```bash
python benchmarks/external_fix_commits.py --workdir /tmp/ctxp-external --output external.json            # clones on first use
python benchmarks/external_fix_commits.py --workdir /tmp/ctxp-external --split heldout --output heldout.json
```

The `tuning` split (click, flask, requests, httpx, rich) was used while developing ranking changes. The `heldout` split (jinja, werkzeug, starlette, attrs, marshmallow) was evaluated once, after the changes were final. Report held-out results separately, and do not tune against them. Like the other retrieval audits, this measures initial file hints only, not agent success or token use. It is not part of CI because it needs network access.

## Historical diagnostic probes

`benchmarks/audit_probes_legacy.py` preserves the original PR #5 defect-reproduction audit. It deliberately asserts historical bugs (including the removed `_reset` helper), so it is not a regression test for current code and is not collected by `unittest discover -s tests`. The observation probe imports ContextPilot from a temporary detached worktree of the pinned release `cc96c40799b4dea57e3e15a2588895fb783d6e2a`, so it runs from a current checkout without switching commits:

```bash
git fetch --unshallow   # only if the clone is shallow; the pinned commit must be in local history
python benchmarks/audit_probes_legacy.py
```

It skips when Git or the pinned commit is unavailable. The original audit commit `1780b5f9994be44e35a54331f6c2f1c4d8a9cb55` remains the historical reference for the PR #5 suite. Current CI uses `tests/test_accounting_regression.py`, `tests/test_retrieval_regression.py`, the other product tests and the dedicated maintenance/retrieval/router benchmarks.
