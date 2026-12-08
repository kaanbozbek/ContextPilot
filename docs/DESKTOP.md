# ContextPilot desktop project manager

The native desktop interface uses Python's standard Tkinter/Tcl-Tk. It runs on Windows, macOS and Linux with Tk installed. No browser directory upload, HTTP mutation endpoint, or extra UI framework is needed.

## Windows

Install/update the development branch using pipx in PowerShell once:

    pipx install --force "git+https://github.com/kaanbozbek/ContextPilot.git@contextpilot-v07-cross-platform"
    pipx inject contextpilot mcp

Launch the desktop app:

    ctxp-ui

Or use ctxp ui. On Windows the gui-script is an executable; create a Start menu or desktop shortcut to the installed ctxp-ui.exe (use (Get-Command ctxp-ui).Source once to find the path). The GUI entry point avoids an open terminal.

## Workflow

1. Browse selects the actual local project directory using the native system folder dialog. Previously initialized projects appear in the dropdown.
2. Initialize project creates local context and Codex/Claude instructions without optional installs or network-dependent Graphify/Repomix.
3. Prepare context previews a task without invoking the agent.
4. Run agent explicitly invokes a configured local Codex or Claude CLI, using existing permission controls. The Git worktree must be clean. Commit or stash your initialization changes first if needed.
5. Optional specialist review delegates at most one extra read-only review to the chosen provider on standard/deep tasks: security, architecture or QA. Fast tasks skip review. It consumes additional tokens; no automatic repair loop.
6. The Agent observability & feedback tab shows provider-reported run usage, duration and check results. The web dashboard also has an Agent Observability section. Missing usage is not zero.
7. Select an actual recorded run and Accept/Reject + save lesson. Only manually approved notes enter local feedback storage; relevant notes are retrieved for future tasks. Do not include secrets. No model training or automatic rule modification occurs.

No live agent or graphical environment is required for unit tests. Real native GUI interaction and authenticated agent execution still require local verification. The web dashboard is read-only and local; the desktop app launches and stops its dashboard process.

The launcher is not an MSI installer; Tkinter is included in normal Windows Python installations, and may need a separate OS package on Linux.
