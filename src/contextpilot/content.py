"""Content generators for .ai-context/*.md, AGENTS.md, and CLAUDE.md.

Mirrors the same "never invent details, write TODO instead" convention:
anything that can be reasonably inferred from manifest files / README is
filled in; everything else is left as an explicit TODO for a human or an
agent to fill in later.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .common import _iter_files, has_backend, has_frontend, has_infra


TODO = "TODO: Fill after project inspection."


def infer_description(root: Path) -> str:
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            desc = data.get("description", "").strip()
            if desc:
                return desc
        except (OSError, json.JSONDecodeError):
            pass

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'^\s*description\s*=\s*"([^"]*)"', text, re.MULTILINE)
        if m and m.group(1).strip():
            return m.group(1).strip()

    for readme in sorted(root.glob("README*")):
        if readme.is_file():
            for line in readme.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and len(line) > 10:
                    return line
        break

    return TODO


def detect_commands(root: Path, types: list[str]) -> str:
    lines: list[str] = []

    if "node" in types:
        pkg = root / "package.json"
        if pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8"))
                scripts = list((data.get("scripts") or {}).keys())
                if scripts:
                    lines.append(f"npm run <script> — available: {','.join(scripts)}")
            except (OSError, json.JSONDecodeError):
                pass

    if "python" in types:
        has_tests = next(_iter_files(root, ["test_*.py", "*_test.py"], max_depth=2), None) is not None
        if has_tests:
            lines.append("pytest")

    if "java-maven" in types:
        lines += ["mvn test", "mvn package"]
    if "java-gradle" in types:
        lines += ["./gradlew test", "./gradlew build"]
    if "go" in types:
        lines += ["go test ./...", "go build ./..."]
    if "rust" in types:
        lines += ["cargo test", "cargo build"]

    return "\n".join(lines) if lines else TODO


def content_overview(root: Path, types: list[str]) -> str:
    desc = infer_description(root)
    cmds = detect_commands(root, types)
    stack = ",".join(types) if types else TODO
    return f"""# Project Overview

**Detected stack:** {stack}

## Purpose
{desc}

## Main files
{TODO} Typical starting points: entrypoint file(s), top-level `src/`, `app/`, or `cmd/` directories.

## Responsibilities
{TODO}

## Dependencies
See manifest file(s) for this stack (package.json / pyproject.toml / requirements.txt /
pom.xml / build.gradle / go.mod / Cargo.toml, whichever apply).

## Important rules
- Do not read `node_modules/`, `dist/`, `build/`, lock files, or logs unless the task requires it.
- Prefer this overview and the relevant `.ai-context/modules/*.md` file over scanning the full repo.

## Test/build commands
{cmds}

## Notes for AI agents
See `AGENTS.md` (generic) and `CLAUDE.md` (Claude Code specific) at the repo root
for the token-usage policy this context package is built around.
"""


def content_architecture(root: Path, types: list[str]) -> str:
    fe = "yes" if has_frontend(root) else "no"
    be = "yes" if has_backend(root) else "no"
    infra = "yes" if has_infra(root) else "no"
    stack = ",".join(types) if types else TODO
    return f"""# Architecture

**Detected stack:** {stack}
**Frontend detected:** {fe}
**Backend detected:** {be}
**Infra/deployment config detected:** {infra}

## Runtime overview
{TODO} Describe how the pieces above talk to each other (e.g. frontend -> backend
API -> database), and where each one runs (container, serverless, VM, etc.).

## Key architectural decisions
{TODO}

## Notes for AI agents
Use this file to understand shape before diving into code. If this file is
stale relative to the actual code, update it as part of your change — see
"When To Update Context" in `CLAUDE.md`.
"""


def content_module_map(root: Path) -> str:
    skip = {".git", "node_modules", ".ai-context", "dist", "build", ".venv", "__pycache__"}
    dirs = sorted(
        d.name for d in root.iterdir()
        if d.is_dir() and d.name not in skip and not d.name.startswith("graphify-out")
    )
    lines = [f"- `{name}/` — TODO: owner/purpose" for name in dirs]
    body = "\n".join(lines) if lines else "(no top-level directories found)"
    return f"""# Module Map

Top-level directories detected at bootstrap time:

{body}

## Notes for AI agents
Keep this map current when directories are added, removed, or change purpose.
Prefer reading only the module relevant to your task.
"""


def content_api_map(root: Path) -> str:
    if has_backend(root):
        return f"""# API Map

## Routes / endpoints
{TODO} (list route -> handler -> purpose).

## Contracts
{TODO} (request/response shapes, versioning approach).

## External integrations
{TODO}

## Notes for AI agents
Update this file whenever a route, contract, or integration changes.
"""
    return f"""# API Map

No backend/API layer was detected at bootstrap time.

{TODO} if this project does expose an API.

## Notes for AI agents
If an API surface is added later, populate this file with routes, contracts,
and external integrations so agents don't need to grep the whole codebase.
"""


def content_infra_map(root: Path, types: list[str]) -> str:
    stack = ",".join(types) if types else "none"
    bullets = []
    if "docker" in types:
        bullets.append("- Docker: build/run via `Dockerfile` / `docker-compose.yml`.")
    if "k8s" in types:
        bullets.append("- Kubernetes manifests detected — check for a `k8s/` or `manifests/` directory.")
    if "helm" in types:
        bullets.append("- Helm chart(s) detected (`Chart.yaml`).")
    if "terraform" in types:
        bullets.append("- Terraform (`*.tf`) detected for infra-as-code.")
    if "ansible" in types:
        bullets.append("- Ansible playbook(s)/roles detected.")
    if "ci" in types:
        bullets.append("- CI pipeline config detected (GitHub Actions / GitLab CI / Azure Pipelines).")
    bullet_block = "\n".join(bullets)
    return f"""# Infra Map

**Detected infra signals:** {stack}

## Deployment
{TODO}
{bullet_block}

## Observability
{TODO} (metrics/logging/tracing stack, dashboards, alerts).

## Notes for AI agents
Update this file whenever deployment topology, CI/CD, or observability setup changes.
"""


_FRONTEND_FRAMEWORK_KEYS = ["react", "vue", "next", "nuxt", "svelte", "@angular/core", "vite"]
_FRONTEND_ENTRYPOINT_NAMES = ["main.tsx", "main.ts", "main.jsx", "App.tsx", "App.jsx", "index.html"]
_BACKEND_ENTRYPOINT_NAMES = ["main.py", "app.py", "manage.py", "asgi.py", "wsgi.py"]
_BACKEND_FRAMEWORK_PATTERNS = [
    ("FastAPI", re.compile(r"=\s*FastAPI\s*\(")),
    ("Flask", re.compile(r"=\s*Flask\s*\(")),
    ("Django", re.compile(r"DJANGO_SETTINGS_MODULE")),
]


def _read_package_json(root: Path) -> dict | None:
    for pkg_path in [root / "package.json", *_iter_files(root, ["package.json"], max_depth=3)]:
        if not pkg_path.is_file():
            continue
        try:
            return json.loads(pkg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    return None


def _frontend_dependencies(root: Path, limit: int = 12) -> list[str]:
    data = _read_package_json(root)
    if not data:
        return []
    return list((data.get("dependencies") or {}).keys())[:limit]


def _detect_frontend_framework(root: Path) -> str | None:
    data = _read_package_json(root)
    if not data:
        return None
    all_deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
    return next((k for k in _FRONTEND_FRAMEWORK_KEYS if k in all_deps), None)


def _find_frontend_entrypoints(root: Path, limit: int = 6) -> list[str]:
    found: list[str] = []
    if (root / "index.html").is_file():
        found.append("index.html")
    for candidate in _iter_files(root, _FRONTEND_ENTRYPOINT_NAMES, max_depth=4):
        rel = str(candidate.relative_to(root))
        if rel not in found:
            found.append(rel)
        if len(found) >= limit:
            break
    return found[:limit]


def _backend_dependencies(root: Path, limit: int = 12) -> list[str]:
    req = root / "requirements.txt"
    if req.is_file():
        names: list[str] = []
        for line in req.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = re.match(r"^([A-Za-z0-9_.\-]+)", stripped)
            if m and m.group(1) not in names:
                names.append(m.group(1))
        return names[:limit]

    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    text = pyproject.read_text(encoding="utf-8", errors="ignore")

    # Poetry-style: a [tool.poetry.dependencies] section, one `name = ...` per line.
    section = re.search(r"\[tool\.poetry\.dependencies\](.*?)(?:\n\[|\Z)", text, re.DOTALL)
    if section:
        names = []
        for line in section.group(1).splitlines():
            key_m = re.match(r'^"?([A-Za-z0-9_.\-]+)"?\s*=', line.strip())
            if key_m and key_m.group(1).lower() != "python" and key_m.group(1) not in names:
                names.append(key_m.group(1))
        if names:
            return names[:limit]

    # PEP 621-style: [project] dependencies = ["fastapi>=0.111", ...]
    array = re.search(r"(?<!\w)dependencies\s*=\s*\[(.*?)\]", text, re.DOTALL)
    if array:
        names = []
        for entry in re.findall(r'"([^"]+)"', array.group(1)):
            name = re.split(r"[<>=\[\s;]", entry, maxsplit=1)[0]
            if name and name not in names:
                names.append(name)
        return names[:limit]

    return []


def _find_backend_entrypoints(root: Path, limit: int = 6) -> list[tuple[str, str | None]]:
    found: list[tuple[str, str | None]] = []
    for candidate in _iter_files(root, _BACKEND_ENTRYPOINT_NAMES, max_depth=4):
        try:
            text = candidate.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(candidate.relative_to(root))
        framework = next((fw for fw, pattern in _BACKEND_FRAMEWORK_PATTERNS if pattern.search(text)), None)
        found.append((rel, framework))
        if len(found) >= limit:
            break
    return found


def content_module_generic(kind: str, detected: bool, root: Path) -> str:
    kind_lc = kind.lower()
    if not detected:
        return f"""# {kind} Module

No dedicated {kind_lc} module was detected at bootstrap time.

{TODO} if this is incorrect, or delete this file if this project will never
have a {kind_lc} layer.
"""

    purpose, main_files_block, deps_block = TODO, TODO, TODO
    from .runtime import detect_runtime_info
    info = detect_runtime_info(root)
    cmds: list[str] = []

    if kind_lc == "frontend":
        framework = _detect_frontend_framework(root)
        purpose = f"{framework.capitalize()}-based frontend UI for this project." if framework else \
            "Frontend UI for this project (framework not auto-detected — check package.json)."
        entrypoints = _find_frontend_entrypoints(root)
        main_files_block = "\n".join(f"- `{f}`" for f in entrypoints) or TODO
        deps = _frontend_dependencies(root)
        deps_block = "\n".join(f"- `{d}`" for d in deps) or TODO
        if info["frontend_cmd"]:
            cmds.append(info["frontend_cmd"])
        cmds += info["build_cmds"]
    elif kind_lc == "backend":
        entrypoints = _find_backend_entrypoints(root)
        framework = next((fw for _, fw in entrypoints if fw), None)
        purpose = f"{framework} backend/API service for this project." if framework else \
            "Backend/API service for this project (framework not auto-detected)."
        main_files_block = "\n".join(f"- `{f}`" + (f" ({fw})" if fw else "") for f, fw in entrypoints) or TODO
        deps = _backend_dependencies(root)
        deps_block = "\n".join(f"- `{d}`" for d in deps) or TODO
        if info["backend_cmd"]:
            cmds.append(info["backend_cmd"])
        cmds += info["test_cmds"]

    cmds_block = "\n".join(f"- `{c}`" for c in cmds) or TODO

    return f"""# {kind} Module

Detected at bootstrap time as present in this repo.

## Purpose
{purpose}

## Main files
{main_files_block}

## Responsibilities
{TODO}

## Dependencies
{deps_block}

## Important rules
- Do not read `node_modules/`, `dist/`, `build/`, lock files, or logs unless the task requires it.
- Prefer this file over scanning the whole {kind_lc} tree.

## Test/build commands
{cmds_block}

## Notes for AI agents
Read this file instead of scanning the whole {kind_lc} tree.
"""


def content_ai_analysis_module(root: Path) -> str:
    signal = "no"
    for manifest in _iter_files(root, ["requirements.txt", "pyproject.toml", "package.json"], max_depth=2):
        try:
            text = manifest.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if re.search(r"torch|tensorflow|scikit-learn|transformers|langchain|openai|anthropic", text, re.IGNORECASE):
            signal = "yes"
            break
    if signal == "no" and next(_iter_files(root, ["*.ipynb"], max_depth=3), None) is not None:
        signal = "yes"

    return f"""# AI/Analysis Module

**AI/ML tooling signals detected:** {signal}

## Purpose
Notes on model usage, prompt engineering, embeddings, notebooks, or data
analysis pipelines in this repo, if any.

## Main files
{TODO} (e.g. `notebooks/`, `models/`, `prompts/`).

## Important rules
- Do not read `.ai-context/repomix-output.xml` or Graphify output into a task
  unless the task specifically needs whole-repo structural context.
- Treat prompt templates and model configs as source of truth over inline
  comments describing them.

## Notes for AI agents
This file exists so AI-specific code (prompts, model configs, eval scripts)
has a scoped home separate from general backend/frontend logic.
"""


AGENTS_MD_BLOCK = """# Agent Context Policy
## Before Coding
1. Run or inspect `git diff --name-only`.
2. Read `.ai-context/00_PROJECT_OVERVIEW.md`.
3. Read only the relevant module file under `.ai-context/modules/`.
4. Use Graphify output if available to understand dependencies.
5. Do not scan the whole repository unless required.
## Token Policy
- Prefer changed hunks over full files.
- Prefer module summaries over full source files.
- Do not read generated folders.
- Do not read dependency folders.
- Do not read lock files unless dependency resolution is the task.
- Do not read logs unless the task is about logs.
- Do not read minified files or sourcemaps.
- Ask for targeted context instead of loading the full repository.
## Search Policy
Prefer targeted search over broad repository scans.

Good:
- `rg -n "HealthScore|health_score" frontend/src/components frontend/src/api`
- `rg -n "calculate_health_score" backend`

Bad:
- `grep -rn "health" .`
- `grep -rn "score" /home/project`

Rules:
1. Use `rg` if available, otherwise use `grep`.
2. Search only relevant folders/files.
3. Limit output with `head -50` when needed.
4. Do not search dependency, build, coverage, generated, log, lock, or binary files.
5. Prefer symbol-level search before reading full files.
## Context Budget Policy
Default context budget:
- Small task: max 10k tokens
- Medium task: max 25k tokens
- Large task: max 50k tokens

Before reading large files:
1. Check file size.
2. Prefer `rg`, symbols, imports, exports and changed hunks.
3. Read full file only if necessary.
4. Do not read files larger than 500 lines without explaining why.
5. Do not read generated, minified, lock, build or dependency files.
## Context Files
- `.ai-context/00_PROJECT_OVERVIEW.md`: high-level project summary.
- `.ai-context/01_ARCHITECTURE.md`: architecture and runtime overview.
- `.ai-context/02_MODULE_MAP.md`: module ownership and boundaries.
- `.ai-context/03_API_MAP.md`: API routes, contracts, and integrations.
- `.ai-context/04_INFRA_MAP.md`: infra, deployment, CI/CD, observability.
- `.ai-context/latest-impact.md`: latest changed files and impact summary.
## Additional Context Files
- `.ai-context/ownership-map.yaml`
- `.ai-context/profiles.yaml`
- `.ai-context/command-policy.md`
- `.ai-context/07_INTEGRATIONS.md`
- `.ai-context/08_RUNTIME_MAP.md`
- `.ai-context/token-report.md`
- `.ai-context/current-task.md`
- `.ai-context/pr-summary.md`
- `.ai-context/errors.md`
- `.ai-context/symbol-map.md`
- `.ai-context/current-bundle.md`
- `.ai-context/test-impact.md`
- `.ai-context/COMMANDS_GUIDE.md`
## Preferred Agent Workflow
1. Read `.ai-context/current-task.md` if present.
2. Read `.ai-context/latest-impact.md`.
3. Read the generated bundle if present.
4. Use `.ai-context/symbol-map.md` before reading full source files.
5. Use `ctxp search` instead of broad grep.
6. Use `ctxp explain <file>` before opening large files.
7. Use `ctxp test-impact` before deciding test commands.
8. Run `ctxp secrets-check` before finalizing.
## Default Workflow
1. Understand the task.
2. Inspect git diff.
3. Read the smallest relevant context file.
4. Read only the necessary source files.
5. Make minimal changes.
6. Update affected `.ai-context` files if architecture, API, infra, or module ownership changes.
7. Run relevant tests or explain why they could not be run.
## Recommended Companion Tools (use if available, never required)
- If a Serena MCP server is connected: prefer `find_symbol` / `find_referencing_symbols` /
  `get_symbols_overview` (LSP-backed, symbol-precise) over grep or reading whole files for
  "who calls this" / "where is this defined" questions. Graphify gives the map; Serena finds
  the exact line.
- If `ast-grep` is available: prefer structural pattern search (matches code shape, not just
  text) over regex/grep when looking for a kind of construct (e.g. "all functions matching X"),
  since it avoids reading files just to filter false-positive text matches."""

CLAUDE_MD_BLOCK = """# Claude Code Instructions
This repository uses ContextPilot, a lightweight context system, to reduce token usage.
## Required First Steps
Before making code changes:
1. Check `git diff --name-only`.
2. Read `.ai-context/00_PROJECT_OVERVIEW.md`.
3. Read only the relevant `.ai-context/modules/*.md` file.
4. Use Graphify output if available.
5. Avoid broad repository scans.
## Do Not Read By Default
- `node_modules/`
- `dist/`
- `build/`
- `coverage/`
- lock files
- logs
- minified files
- sourcemaps
- generated clients
- binary assets
## When To Update Context
Update `.ai-context` only when:
- architecture changes
- module boundaries change
- API contracts change
- infra/deployment changes
- important operational behavior changes
Do not create large documentation dumps. Keep context short, scoped, and useful.
## Recommended Companion Tools (use if available, never required)
- Serena MCP (if connected): prefer `find_symbol` / `find_referencing_symbols` /
  `get_symbols_overview` over grep or full-file reads for precise symbol lookups.
- `ast-grep` (if installed): prefer structural pattern search over regex when the task is
  "find all X-shaped code", not "find this literal string".
## Additional Context Files
See `.ai-context/ownership-map.yaml`, `.ai-context/profiles.yaml`, `.ai-context/command-policy.md`,
`.ai-context/07_INTEGRATIONS.md`, `.ai-context/08_RUNTIME_MAP.md`, `.ai-context/token-report.md`,
`.ai-context/current-task.md`, `.ai-context/pr-summary.md`, `.ai-context/errors.md`,
`.ai-context/symbol-map.md`, `.ai-context/current-bundle.md`, `.ai-context/test-impact.md`,
`.ai-context/COMMANDS_GUIDE.md`.
## Preferred Agent Workflow
1. Read `.ai-context/current-task.md` if present, then `.ai-context/latest-impact.md`.
2. Read the generated bundle if present.
3. Use `.ai-context/symbol-map.md` and `ctxp explain <file>` before reading full source.
4. Use `ctxp search` instead of broad grep.
5. Use `ctxp test-impact` before deciding test commands; `ctxp secrets-check` before finalizing."""


COMMAND_POLICY_MD = """# Command Policy

## Safe Commands
These commands may be run without explicit confirmation when relevant:
- `git status`
- `git diff --name-only`
- `git diff`
- `git branch --show-current`
- `rg ...`
- `grep ...` with targeted paths
- `npm test`
- `npm run build`
- `npm run lint`
- `pytest`
- `ruff check .`
- `docker compose ps`

## Ask Before Running
Ask before running:
- database migrations
- package upgrades
- dependency installation
- `docker compose down`
- commands that modify persistent data
- recursive chmod/chown
- production deployment commands
- commands touching secrets or credentials

## Forbidden Unless Explicitly Requested
Do not run unless explicitly requested:
- `rm -rf`
- deleting migrations
- deleting data volumes
- editing production secrets
- force pushing git branches
- rewriting git history
"""

ERRORS_MD = """# Known Errors

## Frontend type mismatch after API change
Check:
- frontend API types
- frontend hooks
- backend response model
- API map

## Backend model/API mismatch
Check:
- database model
- response schema
- migration
- API route

## Runtime/env issue
Check:
- `.ai-context/08_RUNTIME_MAP.md`
- docker-compose
- env variable names

## Graphify not found
Try:
- `uv tool install graphify`
- `pipx install graphify`
- `python3 -m pip install --user graphify`

## Repomix / npx not found
Install Node.js or ensure `npx` is on PATH.
"""

COMMANDS_GUIDE_MD = """# Commands & Usage Guide

| Command | Purpose | When to Use | Output |
|---|---|---|---|
| `ctxp init` | Creates `.ai-context/`, AGENTS.md, CLAUDE.md, ignore files, default context maps. | Once per project. | Base context structure. |
| `ctxp refresh` | Full refresh: latest-impact, runtime/integration maps, token report, (optionally) Graphify/Repomix. | After structural changes, before a long work session. | `.ai-context/latest-impact.md` + friends. |
| `ctxp refresh --quick` | Updates latest-impact + classification only, skips expensive tools. | Before every task, cheaply. | `.ai-context/latest-impact.md` |
| `ctxp watch` | Foreground watcher, auto-refreshes on file change. | While actively coding. | Continuously updated `latest-impact.md`. |
| `ctxp status` | Shows current `.ai-context` state. | Quick sanity check. | Printed summary. |
| `ctxp task "<task>"` | Generates a profile-scoped starting point for a specific task. | Before starting any task. | `.ai-context/current-task.md` |
| `ctxp task "<task>" --profile fullstack` | Same, scoped to a named profile. | When the task spans frontend+backend. | `.ai-context/current-task.md` |
| `ctxp symbols` | Extracts function/class/import/export/route metadata. | After code structure changes. | `.ai-context/symbol-map.md`, `.ai-context/symbols.json` |
| `ctxp search "<query>"` | Bounded, ignore-aware search (prefers `rg`). | Instead of a broad grep. | `.ai-context/search-results.md` |
| `ctxp bundle "<task>"` | Creates one compact, paste-ready task context file. | Before giving a specific task to Claude/Codex. | `.ai-context/bundles/<task>-context.md` |
| `ctxp test-impact` | Suggests which tests/checks to run based on changed files. | After making changes, before running tests. | `.ai-context/test-impact.md` |
| `ctxp secrets-check` | Scans generated context + changed files for likely secrets. | Before finalizing/committing. | `.ai-context/secrets-report.md` |
| `ctxp drift` | Deep check: stale docs, dead references, unmatched ownership patterns. | Periodically, or when context feels stale. | `.ai-context/drift-report.md` |
| `ctxp index` | Builds the local SQLite metadata index. | After structural changes, before `explain`/`related`. | `.ai-context/index.sqlite` |
| `ctxp explain <file>` | Shows classification, tokens, symbols, imports, related files for one file. | Before opening a large/unfamiliar file. | Printed summary. |
| `ctxp related <file>` | Lists files with overlapping symbols/imports/naming. | Finding callers/consumers of a file. | Printed list. |
| `ctxp fill-todos` | Generates a task packet listing remaining TODOs, for a coding agent to fill (never calls an LLM itself). | When `.ai-context/*.md` still has TODO placeholders left. | `.ai-context/todo-task.md` |
| `ctxp doctor` | Read-only health check of the `.ai-context` package. | Anytime something feels off. | Printed OK/WARN/ERROR list. |
| `ctxp budget` | Estimates token cost of context/changed files. | Before a big task, to gauge cost. | `.ai-context/token-report.md` |
| `ctxp prune --dry-run` | Flags oversized/stale generated context (never deletes). | Periodic hygiene. | Printed report. |
| `ctxp pr-summary` | Conservative PR/commit summary draft from git + impact. | Before opening a PR. | `.ai-context/pr-summary.md` |
| `ctxp mcp` | Runs an MCP server exposing this data to MCP-compatible agents. | When your agent can call local MCP tools. | Local MCP server (stdio). |
| `ctxp dashboard` | Local read-only web dashboard over all of the above. | Browsing context/status visually. | `http://127.0.0.1:8765` |

## Multi-Agent Integration Commands

| Command | Purpose | When to Use | Output |
|---|---|---|---|
| `ctxp integrations` | Shows integration status for Codex, Claude Code, Copilot, Antigravity and MCP | After init or when setting up a new agent | Integration report |
| `ctxp integrations --apply` | Creates safe repo-level integration files | Once per project | AGENTS.md, CLAUDE.md, Copilot instructions, skills, MCP templates |
| `ctxp integrations --dry-run` | Shows what would be created without writing files | Before applying | Dry-run report |
| `ctxp integrations --tool codex` | Handles Codex-specific files | When using Codex only | AGENTS.md updates |
| `ctxp integrations --tool claude` | Handles Claude Code-specific files | When using Claude Code only | CLAUDE.md and Claude skill |
| `ctxp integrations --tool copilot` | Handles Copilot-specific files | When using GitHub Copilot | .github instructions |
| `ctxp integrations --tool antigravity` | Handles Antigravity-specific files | When using Antigravity | Antigravity skill |
| `ctxp mcp-config --print` | Prints generic MCP config | When manually configuring MCP | JSON/TOML snippet |
| `ctxp mcp-config --write-template` | Writes MCP config templates | Before MCP setup | `.ai-context/mcp/*` |

The commands above are also available as `ctxp integrations` / `ctxp mcp-config` and
`contextpilot integrations` / `contextpilot mcp-config` — all three (`ctxp`, `ctxp`,
`contextpilot`) are the same binary.

## Recommended Daily Flow

1. `ctxp status`
2. `ctxp refresh --quick`
3. `ctxp task "describe the task" --profile fullstack`
4. `ctxp symbols`
5. `ctxp bundle "describe the task" --profile fullstack`
6. Give Claude Code the generated bundle, or ask it to read `current-task.md`.
7. After changes: `ctxp test-impact`
8. Run the suggested tests.
9. `ctxp secrets-check`
10. `ctxp drift`
11. `ctxp pr-summary`

## What to Give Claude Code

For small tasks:
- `.ai-context/current-task.md`
- `.ai-context/latest-impact.md`
- the relevant module context file

For medium tasks:
- the generated bundle
- `.ai-context/test-impact.md`
- the relevant `.ai-context/symbol-map.md` section

For large refactors:
- the bundle
- `.ai-context/01_ARCHITECTURE.md`
- the relevant module maps
- `.ai-context/03_API_MAP.md` / `06_DATABASE_MAP.md` / `08_RUNTIME_MAP.md`
"""

MCP_USAGE_MD = """# MCP Usage

## Running the server
```
ctxp mcp
```
Requires the optional `mcp` extra: `pip install 'contextpilot[mcp]'`. Runs over stdio —
register it in your MCP client config (e.g. Claude Code's `.mcp.json`) pointing at
`ctxp mcp` as the command.

## Available Tools
- `contextpilot_bootstrap` — set up/refresh the `.ai-context` package.
- `contextpilot_refresh` — update latest-impact (and optionally Graphify/Repomix).
- `contextpilot_status` — current `.ai-context` state.
- `contextpilot_get_doc` — one scoped doc (overview/architecture/module-map/api-map/infra-map/frontend/backend/infra/ai-analysis/latest-impact).
- `contextpilot_get_graph` — the Graphify dependency graph, if generated.
- `contextpilot_get_token_report` — token comparison: raw repo vs Repomix vs `.ai-context`.
- `contextpilot_get_current_task` — contents of `current-task.md`.
- `contextpilot_get_module_context` — one module's context file by name.
- `contextpilot_get_symbol_map` — contents of `symbol-map.md` (or a JSON summary).
- `contextpilot_search_project` — bounded project search (same engine as `ctxp search`).
- `contextpilot_get_bundle` — generate or return a task-scoped context bundle.
- `contextpilot_get_test_impact` — suggested tests/checks for the current changes.
- `contextpilot_get_command_policy` — safe/ask-first/forbidden command tiers.
- `contextpilot_explain_file` — classification/tokens/symbols/imports for one file (SQLite index).
- `contextpilot_get_related_files` — files with overlapping symbols/imports.
- `contextpilot_check_drift` — run the drift detector and return the report.
- `contextpilot_check_secrets` — run the secrets scanner and return the report (never returns raw values).

## What Each Tool Returns
All tools return a small JSON object (`{"ok": bool, ...}`). File-reading tools return `content`, a
markdown/text string; the rest return structured summaries. Nothing returns raw secret values —
`contextpilot_check_secrets` returns redacted previews only, same as the CLI.

## Limitations
- No LLM API calls are made by this server — every tool is deterministic/local.
- Large full-source files are never returned in full; use `contextpilot_explain_file` first.
- The SQLite index (`.ai-context/index.sqlite`) must be built once with `ctxp index`
  before `explain_file`/`get_related_files` return anything useful.
"""

# ---------------------------------------------------------------------------
# Multi-agent integration content (ctxp integrations --apply). These are
# distinct managed sections from the ctxp bootstrap block above, using
# the `<!-- BEGIN/END CONTEXTPILOT MANAGED SECTION -->` marker instead of
# `ctxp:begin:*`, so both can coexist in AGENTS.md/CLAUDE.md.
# ---------------------------------------------------------------------------

CONTEXTPILOT_AGENTS_BLOCK = """# ContextPilot Agent Instructions

This repository uses ContextPilot for token-efficient AI coding.

## Before Coding
1. Read `.ai-context/current-task.md` if present.
2. Read `.ai-context/latest-impact.md`.
3. Read `.ai-context/current-bundle.md` if present.
4. Read `.ai-context/00_PROJECT_OVERVIEW.md`.
5. Use `.ai-context/symbol-map.md` before reading full source files.
6. Use `ctxp search "<query>"` instead of broad grep.
7. Use `ctxp explain <file>` before opening large files.
8. Use `ctxp test-impact` before choosing tests.
9. Use `ctxp secrets-check` before finalizing.

## Token Policy
Small context first. Full source only when necessary."""

CONTEXTPILOT_CLAUDE_BLOCK = """# ContextPilot Instructions

This repository uses ContextPilot to reduce token usage and guide Claude Code.

## Required First Reads
1. `.ai-context/current-task.md` if present
2. `.ai-context/latest-impact.md`
3. `.ai-context/current-bundle.md` if present
4. `.ai-context/00_PROJECT_OVERVIEW.md`

## Preferred Commands
- `ctxp refresh --quick`
- `ctxp task "<task>" --profile fullstack`
- `ctxp symbols`
- `ctxp search "<query>"`
- `ctxp explain <file>`
- `ctxp related <file>`
- `ctxp test-impact`
- `ctxp secrets-check`

## Rules
- Do not scan the whole repository unless necessary.
- Do not read dependency/build/generated/log/lock/binary files by default.
- Use symbol map before opening large files.
- Read full source only when necessary."""

CONTEXTPILOT_COPILOT_INSTRUCTIONS_MD = """# ContextPilot Instructions For GitHub Copilot

This repository uses ContextPilot for token-efficient AI coding.

Before making changes:
1. Read `.ai-context/current-task.md` if present.
2. Read `.ai-context/latest-impact.md`.
3. Read `.ai-context/current-bundle.md` if present.
4. Read `.ai-context/00_PROJECT_OVERVIEW.md`.
5. Use `.ai-context/symbol-map.md` before reading full source files.
6. Prefer targeted search over broad repository scans.

Useful commands:
- `ctxp refresh --quick`
- `ctxp task "<task>" --profile fullstack`
- `ctxp bundle "<task>" --profile fullstack`
- `ctxp symbols`
- `ctxp search "<query>"`
- `ctxp explain <file>`
- `ctxp test-impact`
- `ctxp secrets-check`

Do not read generated, dependency, build, log, lock, binary or minified files by default."""

CONTEXTPILOT_COPILOT_SHORT_INSTRUCTIONS_MD = """---
applyTo: "**"
---

# ContextPilot (short reference)

See `.github/copilot-instructions.md` for the full workflow. In short: read
`.ai-context/current-task.md`, `.ai-context/latest-impact.md`, and
`.ai-context/current-bundle.md` before making changes; use
`.ai-context/symbol-map.md` before opening full source files; prefer
`ctxp search`/`ctxp explain <file>` over broad scans."""

CONTEXTPILOT_CLAUDE_SKILL_MD = """---
name: contextpilot
description: Use ContextPilot to select minimal relevant project context before coding.
---

# ContextPilot Skill

Use this skill when working in this repository.

## Workflow
1. Read `.ai-context/current-task.md` if present.
2. Read `.ai-context/latest-impact.md`.
3. Read `.ai-context/current-bundle.md` if present.
4. Use `.ai-context/symbol-map.md` before reading full source files.
5. Prefer `ctxp search "<query>"` over broad grep.
6. Use `ctxp explain <file>` before opening large files.
7. Use `ctxp test-impact` before selecting tests.
8. Use `ctxp secrets-check` before final response.

## Principle
Small context first. Full source only when necessary."""

CONTEXTPILOT_ANTIGRAVITY_SKILL_MD = """---
name: contextpilot
description: Use ContextPilot to reduce context usage and select relevant files before coding.
---

# ContextPilot Skill

Use this skill when working in this repository.

## First Reads
1. `.ai-context/current-task.md`
2. `.ai-context/latest-impact.md`
3. `.ai-context/current-bundle.md` if present
4. `.ai-context/00_PROJECT_OVERVIEW.md`

## Recommended Commands
- `ctxp refresh --quick`
- `ctxp task "<task>" --profile fullstack`
- `ctxp bundle "<task>" --profile fullstack`
- `ctxp symbols`
- `ctxp search "<query>"`
- `ctxp explain <file>`
- `ctxp related <file>`
- `ctxp test-impact`

## Rule
Small context first. Full source only when necessary."""

MCP_TEMPLATE_GENERIC = """{
  "mcpServers": {
    "contextpilot": {
      "type": "stdio",
      "command": "ctxp",
      "args": ["mcp"]
    }
  }
}
"""

MCP_TEMPLATE_CLAUDE_CODE = MCP_TEMPLATE_GENERIC

MCP_TEMPLATE_COPILOT = """{
  "servers": {
    "contextpilot": {
      "type": "stdio",
      "command": "ctxp",
      "args": ["mcp"]
    }
  }
}
"""

MCP_TEMPLATE_ANTIGRAVITY = MCP_TEMPLATE_GENERIC

MCP_TEMPLATE_CODEX_TOML = """[mcp_servers.contextpilot]
command = "ctxp"
args = ["mcp"]
"""
