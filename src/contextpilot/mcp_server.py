"""`ctxp mcp` — exposes bootstrap/refresh/status/graph as MCP tools so
Claude Code, KaanAuto, Cursor, or any other MCP client can call them
directly instead of shelling out.

Optional dependency: requires the `mcp` package (`pip install
contextpilot[mcp]`). Kept optional so the core CLI stays zero-dependency
for people who never touch this.

CRITICAL: the stdio transport uses stdout for the JSON-RPC protocol itself.
Every tool here forces OPTS.quiet = True and every underlying subprocess
call in the rest of the package already captures its output instead of
inheriting stdout (see graphify.py/repomix.py/refresh.py) — nothing in this
process may print to real stdout except the MCP framework.
"""
from __future__ import annotations

import json
from pathlib import Path

from .bootstrap import run_bootstrap
from .cli import get_status_data
from .common import OPTS, guard_against_dangerous_root

_DOC_MAP = {
    "overview": "00_PROJECT_OVERVIEW.md",
    "architecture": "01_ARCHITECTURE.md",
    "module-map": "02_MODULE_MAP.md",
    "api-map": "03_API_MAP.md",
    "infra-map": "04_INFRA_MAP.md",
    "frontend": "modules/frontend.md",
    "backend": "modules/backend.md",
    "infra": "modules/infra.md",
    "ai-analysis": "modules/ai-analysis.md",
    "latest-impact": "latest-impact.md",
}


def _run_safely(fn, *args, **kwargs) -> str | None:
    """Run fn with OPTS.quiet forced on; return None on success or a short
    error string on failure. Never lets an exception (including SystemExit
    from the dangerous-root guard) escape and take the MCP server down."""
    old_quiet = OPTS.quiet
    OPTS.quiet = True
    try:
        fn(*args, **kwargs)
        return None
    except SystemExit as exc:
        return f"Aborted (exit code {exc.code})"
    except Exception as exc:  # noqa: BLE001 - a tool call must never crash the server
        return f"{type(exc).__name__}: {exc}"
    finally:
        OPTS.quiet = old_quiet


def _resolve(path: str) -> Path:
    return Path(path).expanduser().resolve()


# Tool schemas are re-sent to the model on every turn, so the default server
# exposes only what an agent uses mid-task. `ctxp mcp --tools all` (or
# CONTEXTPILOT_MCP_TOOLS=all) restores the full maintenance/reporting set.
CORE_TOOLS = frozenset({
    "contextpilot_get_context_bundle", "contextpilot_expand_context", "contextpilot_search_project",
    "contextpilot_explain_file", "contextpilot_get_related_files", "contextpilot_get_test_impact",
})
TOOL_SETS = ("core", "all")


def build_server(tools: str = "core"):
    if tools not in TOOL_SETS:
        raise ValueError(f"Unknown MCP tool set: {tools!r} (choose from {', '.join(TOOL_SETS)})")
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover
        from importlib.util import find_spec
        if find_spec("mcp") is not None:
            # mcp 2.x renamed FastMCP to MCPServer; this server targets 1.x.
            raise SystemExit(
                "The installed 'mcp' package is not compatible (2.x or later). "
                "Run: pip install 'mcp>=1.2,<2'"
            ) from exc
        raise SystemExit(
            "The 'mcp' package isn't installed. Run: pip install 'contextpilot[mcp]'"
        ) from exc

    mcp = FastMCP(
        name="contextpilot",
        instructions=(
            "ContextPilot: task-scoped context with file:line anchors. Start with "
            "contextpilot_get_context_bundle; expand only when evidence is insufficient."
            if tools == "core" else
            "Tools for the ContextPilot project-context system: scoped, token-efficient "
            "project summaries, a dependency graph, and change tracking. Prefer "
            "contextpilot_get_doc over reading the whole repository."
        ),
    )

    def tool():
        def register(fn):
            return mcp.tool()(fn) if tools == "all" or fn.__name__ in CORE_TOOLS else fn
        return register

    @tool()
    def contextpilot_bootstrap(
        path: str = ".",
        force: bool = False,
        install_missing_tools: bool = False,
        use_graphify: bool = True,
        use_repomix: bool = True,
    ) -> dict:
        """Set up (or safely re-run) the .ai-context package for a project:
        generates 00-04_*.md, modules/*.md, AGENTS.md, CLAUDE.md, ignore
        files, and (optionally) Graphify/Repomix output. Idempotent — never
        overwrites existing content unless force=True (and even then, backs
        up first)."""
        root = _resolve(path)
        OPTS.force = force
        OPTS.no_install = not install_missing_tools
        OPTS.no_graphify = not use_graphify
        OPTS.no_repomix = not use_repomix
        OPTS.dry_run = False
        error = _run_safely(run_bootstrap, root)
        return {"ok": error is None, "error": error, "status": get_status_data(root)}

    @tool()
    def contextpilot_refresh(
        path: str = ".",
        quick: bool = True,
        use_graphify: bool = False,
        use_repomix: bool = False,
        with_diff: bool = False,
    ) -> dict:
        """Update .ai-context/latest-impact.md with current git diff/status
        (and optionally re-run Graphify/Repomix). quick=True (default) only
        touches latest-impact.md — fast, safe to call often. with_diff=True
        includes the actual (truncated) patch, not just changed filenames —
        use when you need to see what changed, not just which files."""
        from .refresh import run_refresh
        root = _resolve(path)
        OPTS.quick = quick
        OPTS.no_graphify = not use_graphify
        OPTS.no_repomix = not use_repomix
        OPTS.include_diff_patch = with_diff
        OPTS.dry_run = False
        error = _run_safely(run_refresh, root)
        return {"ok": error is None, "error": error, "status": get_status_data(root)}

    @tool()
    def contextpilot_status(path: str = ".") -> dict:
        """Return the current .ai-context state: detected stack, tool
        availability, and latest-impact.md (changed/staged files, suggested
        docs to read). Returns ok=False if bootstrap hasn't run yet."""
        root = _resolve(path)
        data = get_status_data(root)
        if data is None:
            return {"ok": False, "error": "No .ai-context/ found. Call contextpilot_bootstrap first."}
        return {"ok": True, **data}

    @tool()
    def contextpilot_get_doc(path: str = ".", doc: str = "overview") -> dict:
        """Return one scoped context document instead of the whole repo.
        `doc` is one of: overview, architecture, module-map, api-map,
        infra-map, frontend, backend, infra, ai-analysis, latest-impact."""
        root = _resolve(path)
        rel = _DOC_MAP.get(doc)
        if rel is None:
            return {"ok": False, "error": f"Unknown doc '{doc}'. Valid: {', '.join(_DOC_MAP)}"}
        file_path = root / ".ai-context" / rel
        if not file_path.is_file():
            return {"ok": False, "error": f"{rel} doesn't exist yet. Call contextpilot_bootstrap first."}
        return {"ok": True, "doc": doc, "content": file_path.read_text(encoding="utf-8")}

    @tool()
    def contextpilot_get_graph(path: str = ".") -> dict:
        """Return the Graphify dependency graph (nodes/edges/communities)
        for this project, if it's been generated. Nodes have a `community`
        cluster id and `source_file`/`source_location`; edges have a
        `relation` (e.g. 'defines', 'calls', 'imports')."""
        root = _resolve(path)
        graph_path = root / "graphify-out" / "graph.json"
        if not graph_path.is_file():
            return {"ok": False, "error": "No graphify-out/graph.json yet. Call contextpilot_bootstrap or contextpilot_refresh with use_graphify=True."}
        try:
            data = json.loads(graph_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": f"Could not read graph.json: {exc}"}
        return {"ok": True, "graph": data}

    @tool()
    def contextpilot_get_token_report(path: str = ".") -> dict:
        """Return token-count comparison: raw repo vs Repomix-compressed vs
        the .ai-context package (what AGENTS.md tells agents to read for a
        typical task). Uses the real Claude tokenizer if ANTHROPIC_API_KEY
        is set server-side, otherwise a ~4-chars/token estimate."""
        from .tokens import compute_token_report
        root = _resolve(path)
        try:
            return {"ok": True, **compute_token_report(root)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    @tool()
    def contextpilot_get_project_overview(path: str = ".") -> dict:
        """Return .ai-context/00_PROJECT_OVERVIEW.md — the smallest useful
        starting point for any task on this project."""
        return contextpilot_get_doc(path=path, doc="overview")

    @tool()
    def contextpilot_get_latest_impact(path: str = ".") -> dict:
        """Return .ai-context/latest-impact.md: changed/staged files,
        classification, suggested context files, likely impacted files."""
        return contextpilot_get_doc(path=path, doc="latest-impact")

    @tool()
    def contextpilot_get_current_task(path: str = ".") -> dict:
        """Return .ai-context/current-task.md if a task has been set with
        `ctxp task "..."`, or ok=False if none exists yet."""
        root = _resolve(path)
        file_path = root / ".ai-context" / "current-task.md"
        if not file_path.is_file():
            return {"ok": False, "error": "No current-task.md yet. Call ctxp task first."}
        return {"ok": True, "content": file_path.read_text(encoding="utf-8")}

    @tool()
    def contextpilot_get_module_context(path: str = ".", module: str = "backend") -> dict:
        """Return one module's context file: frontend, backend, infra, or
        ai-analysis."""
        return contextpilot_get_doc(path=path, doc=module)

    @tool()
    def contextpilot_get_symbol_map(path: str = ".") -> dict:
        """Return .ai-context/symbol-map.md (imports/classes/functions/
        routes per file). Run ctxp symbols first if this is empty."""
        root = _resolve(path)
        file_path = root / ".ai-context" / "symbol-map.md"
        if not file_path.is_file():
            return {"ok": False, "error": "No symbol-map.md yet. Call ctxp symbols first."}
        return {"ok": True, "content": file_path.read_text(encoding="utf-8")}

    @tool()
    def contextpilot_search_project(path: str = ".", query: str = "", limit: int = 50, path_filter: str | None = None) -> dict:
        """Bounded, ignore-aware project search (prefers ripgrep). Returns
        matches grouped by file plus suggested context files/searches —
        use instead of a broad grep."""
        from .search import smart_search
        root = _resolve(path)
        result = smart_search(root, query, path_filter, limit)
        return {
            "ok": True, "query": query, "total_matches": result.total_matches, "truncated": result.truncated,
            "matches": [{"path": m.path, "line": m.line, "text": m.text} for m in result.matches],
        }

    @tool()
    def contextpilot_get_context_bundle(path: str = ".", task: str = "", profile: str = "auto") -> dict:
        """Generate (or regenerate) a compact, task-scoped context bundle:
        recommended reads, likely relevant files, suggested searches, test
        impact, and a token estimate. Does not dump full source files."""
        from .bundle import build_bundle
        root = _resolve(path)
        if not task:
            return {"ok": False, "error": "task is required."}
        try:
            return {"ok": True, "content": build_bundle(root, task, profile)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    @tool()
    def contextpilot_expand_context(path: str = ".", query: str = "", path_filter: str | None = None,
                                    offset: int = 0, limit: int = 5, exclude: list[str] | None = None) -> dict:
        """Read-only bounded source locations. Expand only when initial context is insufficient."""
        from .expansion import expand_context
        try:
            return {"ok": True, **expand_context(_resolve(path), query, path_filter, offset, limit, exclude)}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    @tool()
    def contextpilot_get_test_impact(path: str = ".") -> dict:
        """Return suggested test/check commands and manual checks for the
        current changed files. Never claims a test actually passed."""
        from .test_impact import detect_test_commands, render_test_impact
        from .impact import classify_changed_files
        from .common import get_git_changed_files, get_git_staged_files
        root = _resolve(path)
        changed = list(dict.fromkeys(get_git_changed_files(root) + get_git_staged_files(root)))
        classification = classify_changed_files(changed, root)
        commands, manual = detect_test_commands(root, set(classification.keys()))
        return {"ok": True, "content": render_test_impact(root, changed, classification, commands, manual)}

    @tool()
    def contextpilot_get_token_budget(path: str = ".") -> dict:
        """Return the token-budget report: largest context files, largest
        changed files, and any oversized-file warnings."""
        from .budget import compute_budget_report
        root = _resolve(path)
        return {"ok": True, **compute_budget_report(root)}

    @tool()
    def contextpilot_get_command_policy(path: str = ".") -> dict:
        """Return .ai-context/command-policy.md: which shell commands are
        safe to run, which need confirmation, and which are forbidden."""
        root = _resolve(path)
        file_path = root / ".ai-context" / "command-policy.md"
        if not file_path.is_file():
            return {"ok": False, "error": "No command-policy.md yet. Call ctxp bootstrap first."}
        return {"ok": True, "content": file_path.read_text(encoding="utf-8")}

    @tool()
    def contextpilot_explain_file(path: str = ".", file: str = "") -> dict:
        """Return classification, estimated tokens, symbols, imports, and
        related files for one file, using the local SQLite index. Call
        ctxp index first if this returns ok=False."""
        from .indexer import query_index_for_file
        root = _resolve(path)
        info = query_index_for_file(root, file)
        if info is None:
            return {"ok": False, "error": f"No index entry for '{file}'. Run ctxp index first."}
        return {"ok": True, **info}

    @tool()
    def contextpilot_get_related_files(path: str = ".", file: str = "") -> dict:
        """Return files with overlapping symbols/imports/naming with the
        given file (e.g. a backend route's frontend API client)."""
        from .indexer import query_related_files
        root = _resolve(path)
        return {"ok": True, "related": query_related_files(root, file)}

    @tool()
    def contextpilot_check_drift(path: str = ".") -> dict:
        """Run the context drift detector: missing referenced files, stale
        docs, unmatched ownership patterns, broken profile references."""
        from .drift import render_drift_report
        root = _resolve(path)
        return {"ok": True, "content": render_drift_report(root)}

    @tool()
    def contextpilot_check_secrets(path: str = ".") -> dict:
        """Scan .ai-context/ and changed files for likely secrets. Never
        returns raw values — only redacted previews and suspected type."""
        from .secrets import render_secrets_report, scan_for_secrets
        root = _resolve(path)
        findings = scan_for_secrets(root)
        return {"ok": True, "has_findings": bool(findings), "content": render_secrets_report(findings)}

    return mcp


def run_mcp_server(tools: str | None = None) -> int:
    import os
    try:
        server = build_server(tools or os.environ.get("CONTEXTPILOT_MCP_TOOLS", "core"))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    server.run(transport="stdio")
    return 0
