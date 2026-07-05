"""Multi-agent integration: `ctxp integrations` / `ctxp mcp-config`.

Creates safe, repo-level integration files for Codex, Claude Code, GitHub
Copilot, and Antigravity, plus MCP config *templates* (never auto-installed
into any tool's global/user config). Every write here is either a brand-new
file (created once, never silently overwritten) or a clearly marked
`<!-- BEGIN/END CONTEXTPILOT MANAGED SECTION -->` block that coexists with
user content and with the separate ctxp bootstrap block.

Deliberately named `agent_integrations` (not `integrations`) to avoid
colliding with the existing `integrations.py`, which detects *external
services* (Elasticsearch, Datadog, ...) for `07_INTEGRATIONS.md` — an
unrelated, pre-existing concept."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import content
from .common import OPTS, emit_generated, ensure_dir, log_info, write_contextpilot_block

_MCP_DIR = "mcp"


@dataclass
class ToolIntegrationStatus:
    tool_name: str
    auto_supported: bool
    repo_files_created: list[str] = field(default_factory=list)
    repo_files_missing: list[str] = field(default_factory=list)
    manual_steps: list[str] = field(default_factory=list)
    mcp_supported: bool = True
    mcp_auto_config_supported: bool = False
    mcp_template: str = ""
    first_prompt: str = ""
    docs: list[str] = field(default_factory=list)
    status: str = "missing"  # ready | partial | manual_required | missing | template_ready


def _has_block(path: Path) -> bool:
    if not path.is_file():
        return False
    return "CONTEXTPILOT MANAGED SECTION" in path.read_text(encoding="utf-8", errors="ignore")


def apply_codex(root: Path) -> None:
    write_contextpilot_block(root / "AGENTS.md", content.CONTEXTPILOT_AGENTS_BLOCK)


def check_codex(root: Path) -> ToolIntegrationStatus:
    path = root / "AGENTS.md"
    exists = _has_block(path)
    return ToolIntegrationStatus(
        tool_name="Codex",
        auto_supported=True,
        repo_files_created=["AGENTS.md"] if exists else [],
        repo_files_missing=[] if exists else ["AGENTS.md"],
        manual_steps=["Start Codex in this repository and verify it reads AGENTS.md."],
        mcp_supported=True,
        mcp_auto_config_supported=False,
        mcp_template=f".ai-context/{_MCP_DIR}/codex.example.toml",
        first_prompt="Follow AGENTS.md. Start from `.ai-context/current-task.md`, "
                     "`.ai-context/latest-impact.md`, and `.ai-context/current-bundle.md`. "
                     "Use `ctxp search` instead of broad grep.",
        docs=["AGENTS.md", ".ai-context/current-task.md", ".ai-context/latest-impact.md",
              ".ai-context/current-bundle.md", ".ai-context/symbol-map.md"],
        status="ready" if exists else "missing",
    )


def apply_claude(root: Path) -> None:
    write_contextpilot_block(root / "CLAUDE.md", content.CONTEXTPILOT_CLAUDE_BLOCK)
    emit_generated(root / ".claude" / "skills" / "contextpilot" / "SKILL.md", content.CONTEXTPILOT_CLAUDE_SKILL_MD)


def check_claude(root: Path) -> ToolIntegrationStatus:
    claude_md = root / "CLAUDE.md"
    skill = root / ".claude" / "skills" / "contextpilot" / "SKILL.md"
    created = []
    missing = []
    (created if _has_block(claude_md) else missing).append("CLAUDE.md")
    (created if skill.is_file() else missing).append(".claude/skills/contextpilot/SKILL.md")
    return ToolIntegrationStatus(
        tool_name="Claude Code",
        auto_supported=True,
        repo_files_created=created,
        repo_files_missing=missing,
        manual_steps=[
            "Run `/memory` in Claude Code and verify CLAUDE.md is loaded.",
            "If MCP is used, add the generated MCP config manually if automatic registration is not supported.",
        ],
        mcp_supported=True,
        mcp_auto_config_supported=False,
        mcp_template=f".ai-context/{_MCP_DIR}/claude-code.example.json",
        first_prompt="Use ContextPilot. Start from current-task/latest-impact/current-bundle.",
        docs=["CLAUDE.md", ".claude/skills/contextpilot/SKILL.md", ".ai-context/current-task.md",
              ".ai-context/latest-impact.md", ".ai-context/current-bundle.md"],
        status="partial" if created else "missing",
    )


def apply_copilot(root: Path) -> None:
    write_contextpilot_block(root / ".github" / "copilot-instructions.md", content.CONTEXTPILOT_COPILOT_INSTRUCTIONS_MD)
    emit_generated(root / ".github" / "instructions" / "contextpilot.instructions.md",
                    content.CONTEXTPILOT_COPILOT_SHORT_INSTRUCTIONS_MD)


def check_copilot(root: Path) -> ToolIntegrationStatus:
    main_file = root / ".github" / "copilot-instructions.md"
    short_file = root / ".github" / "instructions" / "contextpilot.instructions.md"
    created = []
    missing = []
    (created if _has_block(main_file) else missing).append(".github/copilot-instructions.md")
    (created if short_file.is_file() else missing).append(".github/instructions/contextpilot.instructions.md")
    return ToolIntegrationStatus(
        tool_name="GitHub Copilot",
        auto_supported=True,
        repo_files_created=created,
        repo_files_missing=missing,
        manual_steps=[
            "Verify GitHub Copilot custom instructions are enabled for this repository or workspace.",
            "If using MCP with Copilot, copy the generated MCP config into the Copilot MCP configuration area if required.",
        ],
        mcp_supported=True,
        mcp_auto_config_supported=False,
        mcp_template=f".ai-context/{_MCP_DIR}/copilot.example.json",
        first_prompt="Follow `.github/copilot-instructions.md`. Use ContextPilot current task, "
                     "latest impact, bundle and symbol map.",
        docs=[".github/copilot-instructions.md", ".github/instructions/contextpilot.instructions.md",
              ".ai-context/current-task.md", ".ai-context/latest-impact.md"],
        status="partial" if created else "missing",
    )


def apply_antigravity(root: Path) -> None:
    emit_generated(root / ".agents" / "skills" / "contextpilot" / "SKILL.md", content.CONTEXTPILOT_ANTIGRAVITY_SKILL_MD)


def check_antigravity(root: Path) -> ToolIntegrationStatus:
    skill = root / ".agents" / "skills" / "contextpilot" / "SKILL.md"
    exists = skill.is_file()
    return ToolIntegrationStatus(
        tool_name="Antigravity",
        auto_supported=True,
        repo_files_created=[".agents/skills/contextpilot/SKILL.md"] if exists else [],
        repo_files_missing=[] if exists else [".agents/skills/contextpilot/SKILL.md"],
        manual_steps=[
            "Verify Antigravity recognizes project skills from `.agents/skills/`.",
            "If your Antigravity version expects another plugin/skill path, copy the generated SKILL.md there.",
            f"For MCP, use `.ai-context/{_MCP_DIR}/antigravity.example.json` as a template.",
        ],
        mcp_supported=True,
        mcp_auto_config_supported=False,
        mcp_template=f".ai-context/{_MCP_DIR}/antigravity.example.json",
        first_prompt="Use the ContextPilot skill. Start with `.ai-context/current-task.md`, "
                     "then latest impact and bundle.",
        docs=[".agents/skills/contextpilot/SKILL.md", ".ai-context/current-task.md", ".ai-context/latest-impact.md"],
        # Always "manual_required": which skill path a given Antigravity version honors is
        # not something this tool can verify from the repo alone.
        status="manual_required" if exists else "missing",
    )


def apply_mcp_templates(root: Path) -> None:
    mcp_dir = root / ".ai-context" / _MCP_DIR
    ensure_dir(mcp_dir)
    emit_generated(mcp_dir / "contextpilot-mcp.example.json", content.MCP_TEMPLATE_GENERIC)
    emit_generated(mcp_dir / "claude-code.example.json", content.MCP_TEMPLATE_CLAUDE_CODE)
    emit_generated(mcp_dir / "codex.example.toml", content.MCP_TEMPLATE_CODEX_TOML)
    emit_generated(mcp_dir / "copilot.example.json", content.MCP_TEMPLATE_COPILOT)
    emit_generated(mcp_dir / "antigravity.example.json", content.MCP_TEMPLATE_ANTIGRAVITY)


def check_mcp(root: Path) -> ToolIntegrationStatus:
    mcp_dir = root / ".ai-context" / _MCP_DIR
    expected = ["contextpilot-mcp.example.json", "claude-code.example.json", "codex.example.toml",
                "copilot.example.json", "antigravity.example.json"]
    created = [f".ai-context/{_MCP_DIR}/{f}" for f in expected if (mcp_dir / f).is_file()]
    missing = [f".ai-context/{_MCP_DIR}/{f}" for f in expected if not (mcp_dir / f).is_file()]
    return ToolIntegrationStatus(
        tool_name="MCP",
        auto_supported=True,
        repo_files_created=created,
        repo_files_missing=missing,
        manual_steps=[
            "Run `ctxp mcp` to start the server.",
            "Copy the relevant template into your target tool's MCP configuration.",
            "Restart or reload the tool if required.",
            "Test with a tool call such as `get_latest_impact`.",
        ],
        mcp_supported=True,
        mcp_auto_config_supported=False,
        mcp_template=f".ai-context/{_MCP_DIR}/contextpilot-mcp.example.json",
        first_prompt="ctxp mcp",
        docs=[f".ai-context/{_MCP_DIR}/", ".ai-context/MCP_USAGE.md"],
        # "template_ready" rather than "ready": templates existing doesn't mean any
        # tool has actually registered/loaded the MCP server yet.
        status="template_ready" if created and not missing else ("partial" if created else "missing"),
    )


_ALL_TOOLS = {
    "codex": (check_codex, apply_codex),
    "claude": (check_claude, apply_claude),
    "copilot": (check_copilot, apply_copilot),
    "antigravity": (check_antigravity, apply_antigravity),
    "mcp": (check_mcp, apply_mcp_templates),
}

_STATUS_LABEL = {
    "ready": "Ready",
    "partial": "Partial",
    "manual_required": "Manual Required",
    "missing": "Missing",
    "template_ready": "Template Ready",
}


def collect_statuses(root: Path) -> list[ToolIntegrationStatus]:
    return [check(root) for check, _apply in _ALL_TOOLS.values()]


def apply_tools(root: Path, tool: str | None) -> list[ToolIntegrationStatus]:
    names = [tool] if tool else list(_ALL_TOOLS.keys())
    for name in names:
        if name not in _ALL_TOOLS:
            log_info(f"Unknown tool '{name}' — skipping. Valid: {', '.join(_ALL_TOOLS)}")
            continue
        _check, apply_fn = _ALL_TOOLS[name]
        apply_fn(root)
    return collect_statuses(root)


def render_agent_integrations_md(statuses: list[ToolIntegrationStatus]) -> str:
    rows = "\n".join(
        f"| {s.tool_name} | {', '.join(s.repo_files_created) or '(none yet)'} | "
        f"{s.manual_steps[0] if s.manual_steps else '-'} | {_STATUS_LABEL[s.status]} |"
        for s in statuses
    )
    return f"""# Agent Integrations

## Status Summary

| Tool | Auto-created files | Manual verification required | Status |
|---|---|---|---|
{rows}

## Recommended Universal Workflow

1. `ctxp refresh --quick`
2. `ctxp task "<task>" --profile fullstack`
3. `ctxp symbols`
4. `ctxp bundle "<task>" --profile fullstack`
5. Open your AI coding agent.
6. Ask it to follow ContextPilot instructions.
7. After changes, run `ctxp test-impact`.
8. Run suggested tests.
9. Run `ctxp secrets-check`.
10. Run `ctxp pr-summary`.

## What To Tell Each Agent

### Codex
Use:
"Follow AGENTS.md. Start from `.ai-context/current-task.md`, `.ai-context/latest-impact.md`, and `.ai-context/current-bundle.md`. Use `ctxp search` instead of broad grep."

### Claude Code
Use:
"Follow CLAUDE.md. Verify memory with `/memory` if needed. Use ContextPilot files before reading source."

### GitHub Copilot
Use:
"Follow `.github/copilot-instructions.md`. Use ContextPilot current task, latest impact, bundle and symbol map."

### Antigravity
Use:
"Use the ContextPilot skill. Start with `.ai-context/current-task.md`, then latest impact and bundle."

## MCP Setup

ContextPilot can run as an MCP server:

```bash
ctxp mcp
```

Example MCP config files are under:

```
.ai-context/mcp/
```

Copy the relevant template into your target tool's MCP configuration location if needed.
"""


def run_integrations_command(root: Path, apply: bool, tool: str | None) -> int:
    if apply:
        statuses = apply_tools(root, tool)
        ai_dir = root / ".ai-context"
        ensure_dir(ai_dir)
        content_md = render_agent_integrations_md(statuses)
        if OPTS.dry_run:
            log_info("[dry-run] would write: .ai-context/AGENT_INTEGRATIONS.md")
        else:
            (ai_dir / "AGENT_INTEGRATIONS.md").write_text(content_md, encoding="utf-8")
            log_info("wrote: .ai-context/AGENT_INTEGRATIONS.md")
    else:
        statuses = [check(root) for name, (check, _a) in _ALL_TOOLS.items() if not tool or name == tool]

    print_status_table(statuses)
    return 0


def print_status_table(statuses: list[ToolIntegrationStatus]) -> None:
    headers = ["Tool", "Status", "Auto Files", "Manual Steps", "MCP Template"]
    rows = []
    for s in statuses:
        auto = ", ".join(s.repo_files_created) or "(none)"
        manual = s.manual_steps[0] if s.manual_steps else "-"
        rows.append([s.tool_name, _STATUS_LABEL[s.status], auto, manual, s.mcp_template])

    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows else len(headers[i]) for i in range(len(headers))]
    def fmt_row(cols: list[str]) -> str:
        return " | ".join(c.ljust(widths[i]) for i, c in enumerate(cols))

    print(fmt_row(headers))
    print("-+-".join("-" * w for w in widths))
    for r in rows:
        print(fmt_row(r))


def run_mcp_config_command(root: Path, print_only: bool, write_template: bool) -> int:
    if not print_only and not write_template:
        print_only = True  # bare `ctxp mcp-config` prints the generic template
    if print_only:
        print(content.MCP_TEMPLATE_GENERIC.strip())
        print()
        log_info("This is a generic stdio config. See .ai-context/mcp/ (after --write-template) for tool-specific variants.")
    if write_template:
        apply_mcp_templates(root)
    return 0
