"""ctxp — lightweight, scoped, agent-friendly project context
generator for AI coding assistants.

    ctxp bootstrap [options]     first-time (or repeat) project setup
    ctxp refresh [options]       update latest-impact.md between runs
    ctxp status                  quick look at current context state
    ctxp watch [options]         foreground file watcher, auto-refresh
    ctxp dashboard [options]     local live web view + Graphify graph
    ctxp install-service [opts]  run watch as a systemd/launchd service
    ctxp mcp                     MCP server (stdio) for Claude/KaanAuto/Cursor
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .common import OPTS, detect_repo_root, log_error, log_info


def _add_common_flags(p: argparse.ArgumentParser, *, include_force: bool = False, include_no_install: bool = False, include_quick: bool = False) -> None:
    p.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write/install/run anything.")
    p.add_argument("--no-graphify", action="store_true", help="Skip Graphify entirely, even if it's installed.")
    p.add_argument("--no-repomix", action="store_true", help="Skip Repomix entirely, even if npx is available.")
    p.add_argument("-q", "--quiet", action="store_true", help="Suppress informational output.")
    if include_force:
        p.add_argument("--force", action="store_true", help="Overwrite generated .ai-context files even if they exist (backs up first).")
    if include_no_install:
        p.add_argument("--no-install", action="store_true", help="Do not attempt to install Graphify if it's missing.")
    if include_quick:
        p.add_argument("--quick", action="store_true", help="Only update .ai-context/latest-impact.md; skip Graphify/Repomix.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        # No fixed prog=: this same entry point is installed as both `ctxp`
        # and `contextpilot` — argparse defaults to the basename of
        # whichever alias actually invoked it (sys.argv[0]).
        description="ContextPilot: lightweight, scoped, agent-friendly project context generator (aliases: ctxp, contextpilot).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__} (ContextPilot, aliases: ctxp/contextpilot)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_bootstrap = sub.add_parser("bootstrap", aliases=["init"], help="Set up (or refresh) the .ai-context package for this project.")
    _add_common_flags(p_bootstrap, include_force=True, include_no_install=True)
    p_bootstrap.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_refresh = sub.add_parser("refresh", help="Update latest-impact.md (and optionally Graphify/Repomix) after changes.")
    _add_common_flags(p_refresh, include_quick=True)
    p_refresh.add_argument("--with-diff", action="store_true", help="Include the full (truncated) diff patch in latest-impact.md, not just filenames/stat.")
    p_refresh.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_status = sub.add_parser("status", help="Show the current .ai-context state for this project.")
    p_status.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_tokens = sub.add_parser("tokens", help="Show estimated/exact token counts: raw repo vs Repomix vs .ai-context.")
    p_tokens.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_watch = sub.add_parser("watch", help="Watch for file changes and keep latest-impact.md current (foreground).")
    p_watch.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_watch.add_argument("--interval", type=float, default=2.0, help="Poll interval in seconds (default: 2.0).")
    p_watch.add_argument("--with-graphify", action="store_true", help="Also re-run Graphify (code-only) on change.")
    p_watch.add_argument("--with-repomix", action="store_true", help="Also re-run Repomix on change.")
    p_watch.add_argument("--once", action="store_true", help="Do a single check and exit (no loop).")
    p_watch.add_argument("--with-diff", action="store_true", help="Include the full (truncated) diff patch in latest-impact.md.")
    p_watch.add_argument("-q", "--quiet", action="store_true", help="Suppress informational output.")

    p_dash = sub.add_parser("dashboard", help="Local web dashboard (docs, impact, graph, multi-project). Runs in the background by default.")
    p_dash.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_dash.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765).")
    p_dash.add_argument("--host", default="127.0.0.1", help="Host to bind to (default: 127.0.0.1, local-only).")
    p_dash.add_argument("--interval", type=float, default=2.0, help="Background poll interval in seconds (default: 2.0).")
    p_dash.add_argument("--with-graphify", action="store_true", help="Also re-run Graphify (code-only) on change.")
    p_dash.add_argument("--with-repomix", action="store_true", help="Also re-run Repomix on change.")
    p_dash.add_argument("--no-browser", action="store_true", help="Don't auto-open a browser tab.")
    p_dash.add_argument("--foreground", action="store_true", help="Run blocking in this terminal instead of detaching to the background.")
    p_dash.add_argument("--stop", action="store_true", help="Stop the background dashboard process.")

    p_svc = sub.add_parser("install-service", help="Install `ctxp watch` as a background service (systemd/launchd).")
    p_svc.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_svc.add_argument("--interval", type=float, default=5.0, help="Poll interval in seconds (default: 5.0).")
    p_svc.add_argument("--with-graphify", action="store_true", help="Also re-run Graphify (code-only) on change.")
    p_svc.add_argument("--with-repomix", action="store_true", help="Also re-run Repomix on change.")
    p_svc.add_argument("--uninstall", action="store_true", help="Stop and remove the service for this project.")

    p_mcp = sub.add_parser("mcp", help="Run an MCP server (stdio) exposing ctxp as tools. Requires: pip install 'contextpilot[mcp]'")
    p_mcp.add_argument("--tools", choices=["core", "all"], default=None,
                       help="core (default): the 6 tools agents use mid-task, fewer schema tokens per turn; "
                            "all: every tool. Also settable via CONTEXTPILOT_MCP_TOOLS.")

    p_task = sub.add_parser("task", help="Generate .ai-context/current-task.md scoped to a task description.")
    p_task.add_argument("description", help="Short task description, e.g. \"add health score history chart\".")
    p_task.add_argument("--profile", default="auto", help="Context profile to use (see .ai-context/profiles.yaml). Default: default.")
    p_task.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_task.add_argument("-q", "--quiet", action="store_true", help="Suppress informational output.")
    p_task.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write anything.")

    p_run = sub.add_parser("run", help="Prepare a task or invoke the local Codex/Claude CLI.")
    p_run.add_argument("description")
    p_run.add_argument("--agent", choices=["codex", "claude"], default="codex")
    p_run.add_argument("--execute", action="store_true", help="Explicitly invoke the local agent.")
    p_run.add_argument("--review", action="store_true", help="Allow one additional read-only specialist for non-trivial tasks; uses extra tokens.")
    p_ui = sub.add_parser("ui", help="Open the native project manager with a folder picker.")
    p_ui.add_argument("--create-launcher", nargs="?", const="", default=None, metavar="DIR",
                      help="Write a double-click launcher (ContextPilot.bat on Windows) to DIR, default: your Desktop.")
    p_run.add_argument("--check", action="store_true", help="Run detected checks after execution; trusted projects only.")
    p_run.add_argument("--repair", type=int, choices=range(4), default=0, metavar="N",
                       help="Opt in to up to N automatic repair attempts (1–3); requires --execute, implies --check, trusted projects only.")
    p_run.add_argument("--token-budget", type=int, default=None, metavar="TOKENS",
                       help="Stop additional agent calls when reported usage reaches the per-run budget; not a live provider cap.")
    p_run.add_argument("--context", choices=["auto", "bypass", "light", "deep", "classic"], default="auto",
                       help="Initial context strategy; classic preserves pre-router bundle generation.")
    p_run.add_argument("--model", default=None, help="Optional explicit provider model.")
    p_run.add_argument("--resume", metavar="SESSION_ID", default=None,
                       help="Send the description as a reply to an earlier agent session (implies --execute).")
    p_run.add_argument("path", nargs="?", default=".")

    p_bench = sub.add_parser("benchmark", help="Measure real token savings: plain agent vs `ctxp run` on your own tasks.")
    p_bench.add_argument("--task", action="append", default=[], required=True,
                         help="A task to run in both arms; repeat for several tasks.")
    p_bench.add_argument("--agent", choices=["codex", "claude"], default="claude")
    p_bench.add_argument("--reps", type=int, default=2, help="Repetitions per task and arm (default 2).")
    p_bench.add_argument("--model", required=True, help="Explicit identical model for all arms.")
    p_bench.add_argument("--verify-script", action="append", default=[], help="Trusted external Python acceptance test (one for all tasks or one per task). Receives clone path.")
    p_bench.add_argument("--fixed-control", action="store_true", help="Add classic bundle without adaptive routing.")
    p_bench.add_argument("--policy-control", action="store_true", help="Add plain agent with the runner report policy, but without the context bundle.")
    p_bench.add_argument("--yes", action="store_true", help="Start the runs (they use your agent quota).")
    p_bench.add_argument("path", nargs="?", default=".")

    p_expand = sub.add_parser("expand", help="Find another bounded page of relevant source locations.")
    p_expand.add_argument("query")
    p_expand.add_argument("--path-filter", default=None)
    p_expand.add_argument("--offset", type=int, default=0)
    p_expand.add_argument("--limit", type=int, default=5)
    p_expand.add_argument("--exclude", action="append", default=[])
    p_expand.add_argument("path", nargs="?", default=".")
    p_workflow = sub.add_parser("workflow", help="Validate or execute a sequential multi-agent DAG.")
    p_workflow.add_argument("spec", help="JSON workflow specification")
    p_workflow.add_argument("--execute", action="store_true")
    p_workflow.add_argument("--resume", action="store_true")
    p_workflow.add_argument("--retry-failed", action="store_true")
    p_workflow.add_argument("path", nargs="?", default=".")
    p_runlog = sub.add_parser("run-log", help="Append a short agent-run record to .ai-context/runs/.")
    p_runlog.add_argument("description", help="Short task description for this run.")
    p_runlog.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_runlog.add_argument("-q", "--quiet", action="store_true", help="Suppress informational output.")
    p_runlog.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write anything.")

    p_doctor = sub.add_parser("doctor", help="Read-only health checks for the .ai-context package and project config.")
    p_doctor.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_budget = sub.add_parser("budget", help="Estimate token cost of context/changed files; writes .ai-context/token-report.md.")
    p_budget.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_budget.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write the report.")
    p_budget.add_argument("-q", "--quiet", action="store_true", help="Suppress informational output.")

    p_prune = sub.add_parser("prune", help="Flag oversized/stale context; --apply cleans up backup sprawl (.bak.* files/dirs).")
    p_prune.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_prune.add_argument("--dry-run", action="store_true", help="Preview what --apply would remove without deleting anything.")
    p_prune.add_argument("--apply", action="store_true", help="Actually delete removable *.bak.* backups beyond --keep. Never touches non-backup content.")
    p_prune.add_argument("--keep", type=int, default=2, help="How many most-recent backups to keep per family (default: 2).")

    p_pr = sub.add_parser("pr-summary", help="Generate a conservative PR/commit summary draft from git + latest-impact.")
    p_pr.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_pr.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write the summary.")
    p_pr.add_argument("-q", "--quiet", action="store_true", help="Suppress informational output.")

    p_update = sub.add_parser("update", help="Pull the latest ContextPilot source and reinstall.")
    p_update.add_argument("--source", default=None, help="Local path or git URL to update from (remembered for next time).")
    p_update.add_argument("--check", action="store_true", help="Only show the configured source/current version; do not install.")

    p_symbols = sub.add_parser("symbols", help="Extract lightweight symbol metadata (imports/classes/functions/routes).")
    p_symbols.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_symbols.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write anything.")

    p_search = sub.add_parser("search", help="Bounded, ignore-aware project search (prefers rg).")
    p_search.add_argument("query", help="Search string (matched literally, not as regex).")
    p_search.add_argument("--limit", type=int, default=50, help="Max results to show (default: 50).")
    p_search.add_argument("--path", dest="path_filter", default=None, help="Restrict search to this subpath.")
    p_search.add_argument("--json", action="store_true", help="Print raw JSON matches instead of the markdown report.")
    p_search.add_argument("project_path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_search.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write search-results.md.")

    p_bundle = sub.add_parser("bundle", help="Create one compact, paste-ready task context bundle.")
    p_bundle.add_argument("description", nargs="?", help="Task description. Omit with --latest to reuse current-task.md.")
    p_bundle.add_argument("--profile", default="auto", help="Context profile to use. Default: default.")
    p_bundle.add_argument("--latest", action="store_true", help="Regenerate the bundle from the existing current-task.md instead of a new description.")
    p_bundle.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_bundle.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write anything.")

    p_ti = sub.add_parser("test-impact", help="Suggest which tests/checks to run based on changed files.")
    p_ti.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_ti.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write test-impact.md.")

    p_secrets = sub.add_parser("secrets-check", help="Scan .ai-context/ and changed files for likely secrets (redacted preview only).")
    p_secrets.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")
    p_secrets.add_argument("--strict", action="store_true", help="Exit non-zero if any findings are reported.")
    p_secrets.add_argument("--dry-run", action="store_true", help="Show what would happen; do not write secrets-report.md.")

    p_drift = sub.add_parser("drift", help="Deep check for stale/incorrect .ai-context content.")
    p_drift.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_index = sub.add_parser("index", help="Build/refresh the local SQLite metadata index (.ai-context/index.sqlite).")
    p_index.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_explain = sub.add_parser("explain", help="Explain one file using the local index: classification, tokens, symbols, related files.")
    p_explain.add_argument("file", help="File path, relative to the project root.")
    p_explain.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_related = sub.add_parser("related", help="List files with overlapping symbols/imports/naming with the given file.")
    p_related.add_argument("file", help="File path, relative to the project root.")
    p_related.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_filltodos = sub.add_parser("fill-todos", help="Generate a task packet for a coding agent to fill remaining TODOs. Never calls an LLM itself.")
    p_filltodos.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_integrations = sub.add_parser("integrations", help="Show/apply multi-agent integration files (Codex, Claude Code, Copilot, Antigravity, MCP).")
    p_integrations.add_argument("--apply", action="store_true", help="Create the safe repo-level integration files (idempotent).")
    p_integrations.add_argument("--dry-run", action="store_true", help="Show what --apply would create/update without writing anything.")
    p_integrations.add_argument("--tool", choices=["codex", "claude", "copilot", "antigravity", "mcp"], default=None,
                                 help="Limit to one tool. Default: all.")
    p_integrations.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    p_mcp_config = sub.add_parser("mcp-config", help="Print/write MCP config templates for ContextPilot.")
    p_mcp_config.add_argument("--print", dest="print_config", action="store_true", help="Print the generic MCP config to stdout.")
    p_mcp_config.add_argument("--write-template", action="store_true", help="Write all tool-specific templates under .ai-context/mcp/.")
    p_mcp_config.add_argument("path", nargs="?", default=".", help="Project directory (default: current directory).")

    return parser


def _apply_opts(args: argparse.Namespace) -> None:
    OPTS.dry_run = getattr(args, "dry_run", False)
    OPTS.force = getattr(args, "force", False)
    OPTS.quiet = getattr(args, "quiet", False)
    OPTS.no_install = getattr(args, "no_install", False)
    OPTS.no_graphify = getattr(args, "no_graphify", False)
    OPTS.no_repomix = getattr(args, "no_repomix", False)
    OPTS.quick = getattr(args, "quick", False)
    OPTS.include_diff_patch = getattr(args, "with_diff", False)


def get_status_data(path: Path) -> dict | None:
    """Returns the current .ai-context state as plain data, or None if
    .ai-context/ doesn't exist yet. No printing — safe to call from
    anywhere, including the MCP server."""
    from .common import detect_repo_root
    root = detect_repo_root(path)
    ai_dir = root / ".ai-context"
    if not ai_dir.is_dir():
        return None

    meta = None
    meta_path = ai_dir / ".bootstrap-meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = None

    impact_path = ai_dir / "latest-impact.md"
    latest_impact = impact_path.read_text(encoding="utf-8") if impact_path.is_file() else None

    return {"project_root": str(root), "meta": meta, "latest_impact": latest_impact}


def cmd_status(path: Path) -> int:
    data = get_status_data(path)
    if data is None:
        log_error(f"No .ai-context/ found in {path}. Run `ctxp bootstrap` first.")
        return 1

    print(f"Project: {data['project_root']}\n")
    meta = data["meta"]
    if meta:
        print(f"Last bootstrap:  {meta.get('generated_at', 'unknown')}")
        print(f"Detected stack:  {','.join(meta.get('detected_types', [])) or 'none'}")
        print(f"Graphify:        {meta.get('graphify_available', 'unknown')}")
        print(f"Repomix:         {meta.get('repomix_ran', 'unknown')}\n")

    if data["latest_impact"]:
        print(data["latest_impact"])
    else:
        log_info("No latest-impact.md yet — run `ctxp refresh`.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = build_parser()
    args = parser.parse_args(argv)
    _apply_opts(args)

    command = args.command

    if command == "ui":
        if args.create_launcher is not None:
            from .runview import create_launcher
            launcher = create_launcher(Path(args.create_launcher) if args.create_launcher else None)
            print(f"Launcher written: {launcher}")
            return 0
        from .desktop import main as desktop_main
        return desktop_main()

    if command == "mcp":
        try:
            from .mcp_server import run_mcp_server
        except SystemExit as exc:
            log_error(str(exc))
            return 1
        try:
            return run_mcp_server(args.tools)
        except KeyboardInterrupt:
            return 130

    path_attr = "project_path" if command == "search" else "path"
    path = Path(getattr(args, path_attr, ".")).resolve()
    # A mistyped positional (e.g. `ctxp symbols some_name`) must not silently
    # create `<some_name>/.ai-context` next to the real project.
    if not path.exists():
        log_error(f"Project directory not found: {path}")
        return 2
    if not path.is_dir():
        log_error(f"Not a directory: {path}. Pass a project directory (default: current directory).")
        return 2

    try:
        if command in ("bootstrap", "init"):
            from .bootstrap import run_bootstrap
            return run_bootstrap(path)
        elif command == "refresh":
            from .refresh import run_refresh
            return run_refresh(path)
        elif command == "status":
            return cmd_status(path)
        elif command == "tokens":
            from .tokens import run_tokens_command
            return run_tokens_command(path)
        elif command == "watch":
            from .watcher import run_watch
            return run_watch(path, args.interval, args.with_graphify, args.with_repomix, args.once)
        elif command == "dashboard":
            from .dashboard import run_dashboard
            return run_dashboard(path, args.host, args.port, args.interval,
                                  args.with_graphify, args.with_repomix, args.no_browser,
                                  args.foreground, args.stop)
        elif command == "install-service":
            from .service import run_install_service
            return run_install_service(path, args.interval, args.with_graphify, args.with_repomix, args.uninstall)
        elif command == "task":
            from .task import run_task_command
            return run_task_command(path, args.description, args.profile)
        elif command == "run":
            from .orchestrator import run_agent
            return run_agent(detect_repo_root(path), args.description, args.agent, args.execute, args.check, args.review,
                             resume=args.resume, repair=args.repair, token_budget=args.token_budget, model=args.model, context_mode=args.context)
        elif command == "benchmark":
            from .benchmark import run_benchmark
            return run_benchmark(detect_repo_root(path), args.task, args.agent, args.reps, args.yes, model=args.model,
                                 verify_scripts=args.verify_script, policy_control=args.policy_control, fixed_control=args.fixed_control)
        elif command == "expand":
            import json
            from .expansion import expand_context
            print(json.dumps(expand_context(detect_repo_root(path), args.query, args.path_filter,
                                            args.offset, args.limit, args.exclude), indent=2, ensure_ascii=False))
            return 0
        elif command == "workflow":
            import json
            from .workflow import execute_workflow
            code, result = execute_workflow(detect_repo_root(path),
                                            json.loads(Path(args.spec).read_text(encoding="utf-8")),
                                            args.execute, args.resume, args.retry_failed)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return code
        elif command == "run-log":
            from .task import run_run_log_command
            return run_run_log_command(path, args.description)
        elif command == "doctor":
            from .doctor import run_doctor
            return run_doctor(path)
        elif command == "budget":
            from .budget import run_budget_command
            return run_budget_command(path)
        elif command == "prune":
            from .prune import run_prune_command
            return run_prune_command(path, args.dry_run, args.apply, args.keep)
        elif command == "pr-summary":
            from .summary import run_pr_summary
            return run_pr_summary(path)
        elif command == "update":
            from .update import run_update_command
            return run_update_command(args.source, args.check)
        elif command == "symbols":
            from .symbols import run_symbols_command
            return run_symbols_command(detect_repo_root(path))
        elif command == "search":
            from .search import run_search_command
            return run_search_command(detect_repo_root(path), args.query, args.path_filter, args.limit, args.json)
        elif command == "bundle":
            from .bundle import run_bundle_command, run_bundle_latest_command
            root = detect_repo_root(path)
            if args.latest or not args.description:
                return run_bundle_latest_command(root)
            return run_bundle_command(root, args.description, args.profile)
        elif command == "test-impact":
            from .test_impact import run_test_impact_command
            return run_test_impact_command(detect_repo_root(path))
        elif command == "secrets-check":
            from .secrets import run_secrets_check
            return run_secrets_check(detect_repo_root(path), args.strict)
        elif command == "drift":
            from .drift import run_drift_command
            return run_drift_command(detect_repo_root(path))
        elif command == "index":
            from .indexer import run_index_command
            return run_index_command(detect_repo_root(path))
        elif command == "explain":
            from .indexer import run_explain_command
            return run_explain_command(detect_repo_root(path), args.file)
        elif command == "related":
            from .indexer import run_related_command
            return run_related_command(detect_repo_root(path), args.file)
        elif command == "fill-todos":
            from .todo_fill import run_fill_todos_command
            return run_fill_todos_command(detect_repo_root(path))
        elif command == "integrations":
            from .agent_integrations import run_integrations_command
            root = detect_repo_root(path)
            OPTS.dry_run = OPTS.dry_run or args.dry_run
            apply = args.apply or args.dry_run
            return run_integrations_command(root, apply, args.tool)
        elif command == "mcp-config":
            from .agent_integrations import run_mcp_config_command
            return run_mcp_config_command(detect_repo_root(path), args.print_config, args.write_template)
        else:
            parser.print_help()
            return 1
    except (ValueError, OSError) as exc:
        log_error(str(exc))
        return 2
    except KeyboardInterrupt:
        log_error("Interrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
