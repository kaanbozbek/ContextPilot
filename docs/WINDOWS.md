# Windows native quick start

Use Python 3.10+ and Git for Windows. Open PowerShell, install once:
```powershell
py -m pip install --user pipx
py -m pipx ensurepath
# Reopen PowerShell.
pipx install "git+https://github.com/kaanbozbek/ContextPilot.git"
pipx inject contextpilot mcp
ctxp --version
```

From each repository:
```powershell
ctxp init --no-install --no-graphify --no-repomix
ctxp integrations --apply
ctxp bundle "Kullanıcı giriş ekranını iyileştir" --profile auto
ctxp doctor
```

Use Codex or Claude Code from that same repository; the generated instructions ask the agent to retrieve one task-scoped bundle. MCP registration is optional:
```powershell
codex mcp add contextpilot -- ctxp mcp
claude mcp add --scope user contextpilot -- ctxp mcp
```
If a GUI cannot resolve ctxp, use the full executable path returned by `(Get-Command ctxp).Source` in its MCP configuration. Restart the client after registration. Always pass the actual project path to MCP tools if their working directory differs. Existing agent login and permission settings remain in force.

Dashboard: `ctxp dashboard --foreground`; stop with Ctrl+C. Native Windows background service installation is not supported. Optional Graphify/Repomix may require separate tooling; they are not needed for core context generation. On WSL, install ContextPilot separately inside the Linux environment.

Run regression tests: `python -m unittest discover -s tests -v`.
Token reports are estimates of context sizes, not actual end-to-end agent token savings.
