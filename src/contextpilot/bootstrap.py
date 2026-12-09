"""`ctxp bootstrap` — first-time (and idempotent repeat) setup of the
.ai-context/* package, AGENTS.md/CLAUDE.md, and ignore files for a project."""
from __future__ import annotations

import json
from pathlib import Path

from . import content
from .common import (
    OPTS,
    IGNORE_PATTERNS,
    append_unique_lines,
    apply_ci_defaults,
    command_exists,
    detect_project_type,
    detect_repo_root,
    emit_generated,
    ensure_dir,
    guard_against_dangerous_root,
    has_backend,
    has_frontend,
    has_infra,
    load_project_config,
    log_info,
    log_ok,
    log_step,
    timestamp,
    update_latest_impact,
    write_agent_policy,
)
from .graphify import install_graphify_if_missing, run_graphify_codeonly
from .integrations import generate_integration_map
from .ownership import ensure_ownership_map
from .profiles import ensure_profiles_file
from .repomix import run_repomix
from .runtime import generate_runtime_map


def generate_ignore_files(root: Path) -> None:
    log_step("Writing/merging ignore files")
    append_unique_lines(root / ".aiignore", IGNORE_PATTERNS)
    append_unique_lines(root / ".repomixignore", IGNORE_PATTERNS)


def generate_context_files(root: Path, types: list[str]) -> None:
    log_step("Generating .ai-context files")
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    ensure_dir(ai_dir / "modules")

    emit_generated(ai_dir / "00_PROJECT_OVERVIEW.md", content.content_overview(root, types))
    emit_generated(ai_dir / "01_ARCHITECTURE.md", content.content_architecture(root, types))
    emit_generated(ai_dir / "02_MODULE_MAP.md", content.content_module_map(root))
    emit_generated(ai_dir / "03_API_MAP.md", content.content_api_map(root))
    emit_generated(ai_dir / "04_INFRA_MAP.md", content.content_infra_map(root, types))

    emit_generated(ai_dir / "modules" / "frontend.md", content.content_module_generic("Frontend", has_frontend(root), root))
    emit_generated(ai_dir / "modules" / "backend.md", content.content_module_generic("Backend", has_backend(root), root))
    emit_generated(ai_dir / "modules" / "infra.md", content.content_module_generic("Infra", has_infra(root), root))
    emit_generated(ai_dir / "modules" / "ai-analysis.md", content.content_ai_analysis_module(root))

    generate_integration_map(root)
    generate_runtime_map(root)


def generate_v2_files(root: Path) -> None:
    log_step("Generating v2 context files (ownership map, profiles, command policy, error KB)")
    ai_dir = root / ".ai-context"
    ensure_ownership_map(root)
    ensure_profiles_file(root)
    emit_generated(ai_dir / "command-policy.md", content.COMMAND_POLICY_MD)
    emit_generated(ai_dir / "errors.md", content.ERRORS_MD)


def generate_v3_files(root: Path) -> None:
    log_step("Generating v3 context files (symbols, commands guide, MCP usage docs)")
    ai_dir = root / ".ai-context"
    emit_generated(ai_dir / "COMMANDS_GUIDE.md", content.COMMANDS_GUIDE_MD)
    emit_generated(ai_dir / "MCP_USAGE.md", content.MCP_USAGE_MD)
    from .symbols import run_symbols_command
    run_symbols_command(root)
    from .indexer import run_index_command
    run_index_command(root)


def generate_policy_files(root: Path) -> None:
    log_step("Writing AGENTS.md policy block")
    write_agent_policy(root / "AGENTS.md", "agent-context-policy", content.AGENTS_MD_BLOCK)
    log_step("Writing CLAUDE.md policy block")
    write_agent_policy(root / "CLAUDE.md", "claude-code-instructions", content.CLAUDE_MD_BLOCK)


def write_bootstrap_meta(root: Path, types: list[str], graphify_ok: bool, repomix_ok: bool) -> None:
    path = root / ".ai-context" / ".bootstrap-meta.json"
    if OPTS.dry_run:
        log_info("[dry-run] would write: .ai-context/.bootstrap-meta.json")
        return
    data = {
        "generated_at": timestamp(),
        "generator": "contextpilot",
        "detected_types": types,
        "graphify_available": graphify_ok,
        "repomix_ran": repomix_ok,
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    log_ok("wrote: .ai-context/.bootstrap-meta.json")


def print_gitignore_hint(root: Path) -> None:
    if OPTS.quiet:
        return
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return
    existing = set(gitignore.read_text(encoding="utf-8").splitlines())
    missing = [p for p in ("graphify-out/", ".ai-context/repomix-output.xml") if p not in existing]
    if missing:
        print()
        log_info("Tip: .gitignore doesn't yet exclude these generated artifacts (not added automatically):")
        for p in missing:
            print(f"         {p}")


def print_summary(root: Path, types: list[str], graphify_ok: bool, repomix_ok: bool) -> None:
    if OPTS.quiet:
        return
    print()
    log_step("Summary")
    log_info(f"Project root:        {root}")
    log_info(f"Detected stack:      {','.join(types) if types else 'none detected'}")
    log_info(f"Graphify available:  {str(graphify_ok).lower()}")
    log_info(f"Repomix ran:         {str(repomix_ok).lower()}")
    if OPTS.dry_run:
        log_info("(dry-run: nothing was actually written, installed, or run)")

    print_gitignore_hint(root)

    print()
    log_info("Next steps:")
    log_info("  - Review .ai-context/*.md and replace TODOs with real project detail.")
    log_info("  - Run `ctxp refresh` after future changes to keep latest-impact.md current.")
    log_info("  - Commit .ai-context/, AGENTS.md, CLAUDE.md, .aiignore, .repomixignore so agents share this context.")


def run_bootstrap(start_dir: Path) -> int:
    apply_ci_defaults()

    root = detect_repo_root(start_dir)
    guard_against_dangerous_root(root)
    load_project_config(root)

    log_step("ContextPilot Bootstrap")
    log_info(f"Project root: {root}")
    if OPTS.dry_run:
        log_info("Running in --dry-run mode: no files will be written, nothing will be installed or run.")

    types = detect_project_type(root)
    log_info(f"Detected project types: {','.join(types) if types else 'none detected'}")

    graphify_ok = False
    if OPTS.no_graphify:
        log_info("Skipping Graphify entirely (--no-graphify).")
    else:
        graphify_ok = install_graphify_if_missing()
        if graphify_ok or command_exists("graphify"):
            graphify_ok = True
            run_graphify_codeonly(root)

    repomix_ok = run_repomix(root)

    generate_ignore_files(root)
    generate_context_files(root, types)
    generate_v2_files(root)
    generate_v3_files(root)
    generate_policy_files(root)
    update_latest_impact(root)
    write_bootstrap_meta(root, types, graphify_ok, repomix_ok)

    print_summary(root, types, graphify_ok, repomix_ok)
    return 0
