# ContextPilot (`ctxp` / `contextpilot`)

Lightweight, scoped, agent-friendly project context generator — reduces AI
coding token usage by giving Claude Code / Codex / GitHub Copilot /
Antigravity / Cursor a small, curated context package instead of the whole
repo.

**Core principle: small context first, full source only when necessary.**

No script-copying, no `scripts/` folder per project — install once, run
`ctxp` from inside any project. Pure standard library — zero third-party
runtime dependencies (the optional MCP server is the one exception).

## Install

Pick one:

```bash
# Recommended: isolated global install, doesn't touch your other Python envs
brew install pipx        # if you don't have pipx yet (macOS/Linuxbrew)
pipx install .           # from this folder
```

```bash
# Or: plain pip (into your current environment / venv)
pip install .
```

```bash
# Or: build once, install the wheel anywhere (no network needed after this)
python3 -m build --wheel
pip install dist/contextpilot-*-py3-none-any.whl
```

Requires Python 3.10+. Both `ctxp` and `contextpilot` are installed as
identical aliases for the same binary — use whichever you prefer.

## Windows

Native Windows PowerShell setup, Codex and Claude Code integration, and known limitations: [Windows guide](docs/WINDOWS.md). Core commands do not require Graphify or Repomix.

## Quick start

```bash
cd your-project/
ctxp init                                  # first-time setup (safe to re-run)
ctxp integrations --apply                  # Codex/Claude/Copilot/Antigravity + MCP templates
ctxp dashboard                             # local web view, runs in the background

ctxp task "add health score history chart" --profile fullstack
ctxp symbols
ctxp bundle "add health score history chart" --profile fullstack
# → give the generated bundle (or current-task.md) to your coding agent

# after the agent makes changes:
ctxp test-impact
ctxp secrets-check
ctxp drift
ctxp pr-summary
```

## Command reference

### Core context

| Command | Purpose |
|---|---|
| `ctxp init` | Creates `.ai-context/`, `AGENTS.md`, `CLAUDE.md`, ignore files, symbol map, index. |
| `ctxp refresh` | Full refresh: latest-impact, runtime/integration maps, token report, optional Graphify/Repomix. |
| `ctxp refresh --quick` | Just `latest-impact.md` + classification — cheap, safe to run before every task. |
| `ctxp watch` | Foreground file watcher, auto-refreshes on change. |
| `ctxp status` | Quick look at current `.ai-context` state. |
| `ctxp doctor` | Read-only health check (missing files, staleness, tool availability). |
| `ctxp update` | Pulls the latest ContextPilot source from a configured location and reinstalls. |

### Task-scoped context

| Command | Purpose |
|---|---|
| `ctxp task "<description>" [--profile NAME]` | Generates `.ai-context/current-task.md` scoped to one task. |
| `ctxp symbols` | Extracts imports/classes/functions/routes per file → `symbol-map.md` + `symbols.json`. |
| `ctxp search "<query>" [--path DIR] [--limit N]` | Bounded, ignore-aware search (prefers `rg`). |
| `ctxp bundle "<description>" [--profile NAME]` / `--latest` | One compact, paste-ready context bundle for a specific task. |
| `ctxp index` | Builds the local SQLite metadata index (files/symbols/imports/ownership). |
| `ctxp explain <file>` | Classification, tokens, symbols, imports, related files for one file. |
| `ctxp related <file>` | Files with overlapping symbols/imports/naming. |

### Quality & safety

| Command | Purpose |
|---|---|
| `ctxp test-impact` | Suggests which tests/checks to run based on changed files. |
| `ctxp secrets-check [--strict]` | Scans `.ai-context/` + changed files for likely secrets (redacted preview only). |
| `ctxp drift` | Deep check: stale docs, dead file references, unmatched ownership patterns. |
| `ctxp fill-todos` | Generates a task packet listing remaining TODOs for a coding agent to fill — never calls an LLM itself. |
| `ctxp budget` | Token cost estimate for context/changed files. |
| `ctxp prune [--apply] [--keep N]` | Flags oversized/stale context; `--apply` cleans up `*.bak.*` backup sprawl. |
| `ctxp pr-summary` | Conservative PR/commit summary draft from git + impact (never claims tests passed). |

### Multi-agent integration

| Command | Purpose |
|---|---|
| `ctxp integrations [--apply] [--dry-run] [--tool codex\|claude\|copilot\|antigravity\|mcp]` | Status of / creates safe repo-level integration files for each tool. |
| `ctxp mcp-config [--print] [--write-template]` | Prints or writes MCP config templates for each tool. |
| `ctxp mcp` | Runs an MCP server (stdio) exposing ContextPilot data — 20 tools, see `.ai-context/MCP_USAGE.md`. |

### Native desktop UI

Run `ctxp-ui` (or `ctxp ui`) to browse local folders, initialize projects, prepare and run tasks, view usage and approve feedback. See [Desktop project manager](docs/DESKTOP.md). Optional specialist review uses one extra read-only agent only for non-trivial tasks.

## Experimental agent runner

See [Agent workflow](docs/AGENT_WORKFLOW.md) for opt-in Codex/Claude CLI execution and usage telemetry. `ctxp run` prepares only unless `--execute` is supplied.

## Dashboard

| Command | Purpose |
|---|---|
| `ctxp dashboard [--port N] [--foreground] [--stop]` | Local web dashboard. Runs detached in the background by default. |

Run `ctxp <command> --help` for the full flag list on any command.

## Dashboard

`ctxp dashboard` starts a local, read-only web view (default
`http://127.0.0.1:8765`) and — unlike most CLIs — **runs in the background
by default**: it returns control to your shell immediately, writes a PID
file and log under `~/.contextpilot/`, and `ctxp dashboard --stop` kills it.
Pass `--foreground` for the old blocking behavior.

**Multi-project**: every project `ctxp init`/`ctxp dashboard` has touched
is registered in `~/.contextpilot/projects.json`. A single running
dashboard instance can switch between all of them from the sidebar
dropdown — no restart needed when you `cd` into a different project and
run `ctxp dashboard` again (it detects the running instance and just
registers the new project).

Sections: Project Overview/Architecture/Module Map/API/Infra/Integrations/
Runtime maps, per-module docs (with a TODO-completeness badge), Latest
Impact, Current Task, Fill-TODOs Task, Dependency Graph, Token Budget,
Symbol Map, Test Impact, Drift, Secrets, Bundles, Command Policy,
Commands & Usage Guide, Agent Integrations.

The dependency graph (D3, built from Graphify's `graph.json`) has a
search box, a per-community legend with show/hide toggles, and a click-to-
inspect info panel with a clickable neighbor list — modeled on Graphify's
own `graph.html` viewer. Only well-connected nodes are labeled by default
(hover reveals any label) so dense graphs stay readable.

## Estimating context size (not actual agent usage)

```bash
ctxp budget      # per-file breakdown + warnings, writes token-report.md
ctxp tokens      # whole-repo vs Repomix vs .ai-context comparison
```

`ctxp tokens` reports two `.ai-context` numbers, not one:
- **Typical single task**: `00_PROJECT_OVERVIEW.md` + `latest-impact.md` +
  the largest module doc — an illustrative legacy context-size estimate, not a measurement of agent usage.
- **Full package**: every doc summed — the ceiling if something reads
  literally everything generated (rare — onboarding/audit, not normal use).

Both are compared against the whole repo read raw, and against Repomix's
already-compressed pack. Uses a ~4 chars/token estimate by default; opt in with `CONTEXTPILOT_REMOTE_TOKEN_COUNT=1` and set
`ANTHROPIC_API_KEY` to allow it to call the real `/v1/messages/count_tokens`
endpoint for an exact count instead (plain stdlib HTTP, silently falls
back to the estimate if the key is missing or the call fails).

## Multi-agent integration

```bash
ctxp integrations --apply
```

Creates, per tool, only what that tool actually reads — never touches
global/user config, never writes secret values:

| Tool | Files created | Status model |
|---|---|---|
| Codex | `AGENTS.md` (managed section) | Ready once the file exists |
| Claude Code | `CLAUDE.md` + `.claude/skills/contextpilot/SKILL.md` | Partial — verify with `/memory` |
| GitHub Copilot | `.github/copilot-instructions.md` + `.github/instructions/contextpilot.instructions.md` | Partial — verify repo custom instructions are enabled |
| Antigravity | `.agents/skills/contextpilot/SKILL.md` | Manual Required — skill path is version-dependent |
| MCP | `.ai-context/mcp/*.example.{json,toml}` templates | Template Ready — copy into your tool's MCP config manually |

Check status any time with `ctxp integrations`; see
`.ai-context/AGENT_INTEGRATIONS.md` and `.ai-context/COMMANDS_GUIDE.md`
(also rendered in the dashboard) for the full recommended workflow.

## MCP server

```bash
pip install 'contextpilot[mcp]'   # optional dependency, only needed for this
ctxp mcp
```

Connect it to Claude Code:

```bash
claude mcp add --scope user contextpilot -- ctxp mcp   # all projects
# or, per project:
cd your-project/ && claude mcp add contextpilot -- ctxp mcp
```

For other clients (Codex, Copilot, Antigravity, Claude Desktop, Cursor,
...) see `.ai-context/mcp/*.example.*` after `ctxp mcp-config --write-template`,
or `.ai-context/MCP_USAGE.md` for the full tool list (20 tools: bootstrap/
refresh/status/doc/graph/token-report/current-task/module-context/
symbol-map/search/bundle/test-impact/token-budget/command-policy/
explain-file/related-files/drift/secrets — never returns raw secret
values or full source files by default).

## What it creates

- `.ai-context/00_PROJECT_OVERVIEW.md` … `08_RUNTIME_MAP.md` — scoped summaries
- `.ai-context/modules/*.md` — frontend/backend/infra/ai-analysis notes,
  auto-filled from real manifests (`package.json`, `pyproject.toml`,
  detected entrypoints) where possible — only genuinely undeterminable
  fields (like "Responsibilities") stay as `TODO: Fill after project
  inspection.` for a human or `ctxp fill-todos` + an agent to complete
- `.ai-context/ownership-map.yaml` / `profiles.yaml` — path→module routing, context profiles
- `.ai-context/symbol-map.md` / `symbols.json` / `index.sqlite` — lightweight code shape, no full source
- `.ai-context/latest-impact.md` — kept current by `ctxp refresh`
- `AGENTS.md` / `CLAUDE.md` — token-usage policy + ContextPilot managed sections (safe to re-run)
- `.aiignore` / `.repomixignore` — merged, never duplicated
- Graphify (`graphify-out/`) and Repomix (`.ai-context/repomix-output.xml`) output, if available

## Notes

- **Graphify runs code-only automatically**, no `rsync` needed — copies
  only real source-code files into a temp dir, runs `graphify . --no-viz`
  there (no LLM API key prompt), then moves `graphify-out/` back. A
  previous `graphify-out/` is preserved as `graphify-out.bak.<timestamp>/`
  — run `ctxp prune --apply` periodically to clean old backups (keeps the
  2 most recent per family by default).
- Works without git (falls back to the current directory) but changed/
  staged file tracking in `latest-impact.md` needs git.
- Per-project overrides via `.ai-context.conf` at the repo root:
  `SKIP_GRAPHIFY=true` / `SKIP_REPOMIX=true` / `REPOMIX_EXTRA_ARGS="..."` /
  `GRAPHIFY_CODE_EXTENSIONS="..."`.
- Set `CI=true` and it defaults to `--no-install` automatically (override
  with `CONTEXTPILOT_ALLOW_INSTALL_IN_CI=true`).

## Updating

```bash
ctxp update --source /path/to/contextpilot        # a local checkout
ctxp update --source https://github.com/kaanbozbek/ContextPilot.git
ctxp update --check                                # just show current version + configured source
```

The source is remembered after the first `--source` call — later,
`ctxp update` alone is enough. Never reaches out to a remote you haven't
explicitly pointed it at.

## License

MIT


### Adaptive initial context budget

`ctxp bundle` and `ctxp run` automatically choose an advisory scope using the same bilingual task router: fast (~300 estimated tokens / up to 3 paths), standard (~500 / up to 8 paths), or deep (~900 / up to 16 paths). Explicit paths, complete identifiers and quoted literals outrank loose terms. Fresh SQLite symbol metadata is used as a hint and checked against live source; Git/source fallback handles missing or stale index entries. Exact hits do not fill spare slots with unrelated documentation. The budget preserves the original task and core constraints, adding complete optional entries only while they fit. Long required instructions can exceed the target and are labeled accordingly. These are initial bundle estimates, not limits on provider usage, and the agent must expand scope when actual evidence requires it.


### Opt-in automated test and repair loop

Run in a trusted Git project: `ctxp run "Fix the failing login flow" --agent claude --execute --repair 2`. The `--repair N` flag (1–3) implies `--check`, resumes the same agent session, and stops on passing checks, missing/error checks, permission denials, missing session, repeated failure fingerprints, or retry exhaustion. Previously selected checks remain in the plan. The desktop has an opt-in two-retry checkbox. Test output is temporarily captured to fingerprint failures; only check names and exit codes enter the repair prompt, not raw logs. Each attempt is included in telemetry; missing provider usage is marked incomplete. This is not a sandbox for project test scripts, a proof of task correctness, or a hard token cap. Review the final diff; no automatic commit or push.


### Per-run reported token budget

`ctxp run "Refactor authentication" --agent codex --execute --repair 2 --review --token-budget 100000` enables a per-invocation allowance for the initial agent, repair calls and specialist review. Codex cached input is a subset of input tokens; Claude's cache creation/read counts are additional. The first call is always allowed, and additional calls are blocked when the reported total reaches the limit or required input/output counters are missing. Tests can still run without new agent calls. An active call can exceed the budget: this is **between-call enforcement, not a hard provider-side cap**, and it does not measure tokens omitted by the provider (e.g. unreported subagents). Optional cache counters contribute zero when absent. A new manual `--resume` invocation uses its own allowance; the desktop field applies to new task runs. An exceeded budget, incomplete usage or budget-blocked stage returns nonzero even if checks passed. Telemetry stores each stage's reported total and blocked stages; review usage remains separate in the legacy usage field.


### On-demand context and sequential multi-agent workflows

`ctxp expand "login validation" --limit 5` returns file locations and up to three matching line numbers per file, without copying source. Use `--offset`, `--path-filter` and repeated `--exclude` to narrow or page results. MCP clients can call `contextpilot_expand_context`. Search is bounded, not exhaustive.

A workflow is an explicit JSON DAG, for example:

```json
{"id":"login-change","token_budget":100000,"nodes":[{"id":"api","agent":"claude","task":"Update login API","check":true},{"id":"ui","agent":"codex","task":"Update login UI","depends_on":["api"],"check":true,"repair":1}]}
```

`ctxp workflow workflow.json` validates and previews the execution order. Add `--execute` to run it in a trusted clean Git project. Nodes run sequentially, sharing the working tree; no parallel writers, commits or pushes. Checkpoints in `.ai-context/workflows/` store successful nodes, usage, and a fingerprint of HEAD/index/tracked changes and nonignored untracked files. `--execute --resume` skips passed nodes if the spec and tree still match; `--retry-failed` explicitly allows retry of a failed node. Interrupted in-flight nodes are not automatically replayed. A stale lock requires manual inspection. Optional total token budget gates node starts and repair/review calls; provider-omitted tokens and ignored files are not covered. This is a CLI MVP, not autonomous decomposition or distributed scheduling.


### Reproducible offline benchmark

Compare initial bundle generation against a fixed baseline checkout using `python benchmarks/compare_bundles.py --baseline-tree /path/to/baseline --repeats 5 --output benchmark.json`. Both versions query the same repo snapshot and a fixed synthetic fixture; execution order alternates. The report includes estimated bundle tokens, median preparation latency, and minimum recall of predeclared target file hints. The benchmark does not invoke a model, measure agent usage, or prove task correctness. The cross-platform CI runs this comparison once on Linux/Python 3.12.


### Quality-gated live A/B benchmark (schema v2)

Use an explicit provider model and an independent, trusted Python acceptance script outside the repository. The script receives the disposable clone's absolute path as its first argument. It must evaluate the requested result (not merely agent exit status); import and run code from that clone, not an installed copy of the original package. Supply one script for all tasks or one per task.

```bash
ctxp benchmark --agent claude --model YOUR_PINNED_MODEL --task "Fix a specific reproducible issue" --verify-script /absolute/path/acceptance.py --reps 3 --policy-control
# Review the planned invocation count, then repeat with --yes to spend quota.
```

Both primary arms start from independent Git clones of the same commit with the same neutral project instructions. The optional policy-only arm adds the short-report/subagent policy without adding a context bundle. The model, CLI version, source SHA, verifier hash and every attempt are recorded. Failed runs and unknown usage remain visible. The savings headline is deliberately withheld unless **all planned primary pairs** pass their independent acceptance tests and have complete, positive usage. Earlier schema records are retained on disk but excluded from the headline. This is not an OS sandbox, and global agent settings, provider cache behavior and model aliases can still affect results. Use trusted repositories and verifiers; no automatic production commits or pushes.

The token budget remains a **between-call guard**, not a live provider cap.


For the post-audit retrieval comparison, use `python benchmarks/retrieval_audit.py --baseline-tree /path/to/cc96c40 --reps 3 --output retrieval-audit.json`. CI compares both versions on the same immutable source tree, plus a 4,251-file Git fixture with cold and indexed retrieval. Results report expected path coverage, hint count, estimated bundle size and median preparation time; none is a measurement of agent task success or provider tokens. The additional cases are not a blinded external benchmark.


### Real maintenance A/B suite

`python benchmarks/maintenance_ab.py --verify-only` validates four independent task oracles against a pinned historical buggy snapshot and minimal reference fixes. It never invokes an agent. For real measurements, install the candidate checkout and authenticate the selected CLI, then run `python benchmarks/maintenance_ab.py --agent claude --model YOUR_EXACT_MODEL --reps 3 --policy-control --execute`. This launches 36 sessions (24 without the policy control). Each arm edits the same historical commit, while the assisted arm uses the current implementation. The suite saves raw results, diffs, verifier outcomes, model and implementation revision. No live savings claim is produced by CI. The external verifier is trusted code and the clones are not security sandboxes; run only in a disposable environment with trusted repositories and agents.

The historical maintenance target is fetched at depth one, and verifier hashes are checked before and after execution. This reduces accidental leakage and detects changes; it does not protect against malicious agents sharing the same OS account. The large retrieval audit reports actual index coverage and checks that the warm target is present. The default index inventory remains bounded (4,000 files); source lookup is still needed for files outside it.


### Plain Git retrieval control

`python benchmarks/plain_retrieval.py --target /path/to/pinned-checkout --reps 3 --output plain-retrieval.json` compares targeted Git definition/reference search with ContextPilot on the same 16 maintenance prompts, capping both at eight file hints. Reports recall at three/eight, latency and hypothetical full-file read estimates; not actual agent token consumption. Natural-language query terms are explicit in the script. No API calls.


### Selective initial context routing

`ctxp run "Fix parse_usage" --context auto --execute` uses a conservative deterministic router (no model call). `auto` bypasses bundle generation for a verified single explicit path or unique tracked declaration in an apparently local task; risk/cross-cutting requests use deep context, other requests use light context. The router is a heuristic, not a semantic proof. Bypass retains runner policy, optional checks, repair, budget guard and usage telemetry; it is not the same as a bare provider invocation. The agent can still read files normally. `--context bypass|light|deep|classic` overrides the choice; classic retains the previous bundle generation behavior. Desktop mode selection and run telemetry expose the decision. Explicit `ctxp bundle` remains a full preparation command. The maintenance suite accepts both `--policy-control` and `--fixed-control` to compare four arms; the classic arm has its own quality-gated comparison. No model-token savings are inferred from bypass counts.
