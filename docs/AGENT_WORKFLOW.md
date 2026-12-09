# Experimental local agent runner

Use interactive Codex or Claude Code normally after applying integrations. Native discovery is the default when sufficient; request a scoped ContextPilot bundle only when it helps. Explicit `ctxp run` still prepares a bundle. No separate LLM is needed for retrieval. Re-run `ctxp integrations --apply` to consolidate managed AGENTS.md/CLAUDE.md blocks. Existing generated skill files are intentionally preserved unless explicitly replaced; inspect and update them separately if they contain older mandatory workflows.

Prepare only:
```powershell
ctxp run "Sertifika risk skorunu iyileştir"
```
Execute in a clean, trusted Git project with an authenticated local CLI:
```powershell
ctxp run "Sertifika risk skorunu iyileştir" --agent codex --execute --check
ctxp run "Dashboard filtrelerini düzelt" --agent claude --execute --check
```
The runner uses normal client permission controls. Claude non-interactive permissions may deny edits or shell commands; configure narrow rules rather than bypassing them. The optional check stage executes detected repository scripts. No automatic commit/push. Review actual changes before committing.

Provider-reported token usage and check results are recorded locally in .ai-context/agent-usage.jsonl. Missing usage is an empty object, not zero tokens. No task text or raw transcript is persisted by the runner. A zero exit code is not proof of correctness. Routing is advisory. Explicit repair, review, workflow and between-call budget options remain opt-in. See [external three-arm benchmark](BENCHMARK_PROTOCOL.md) for independent quality-controlled evaluation.

Keep a short human-reviewed PROJECT_MEMORY.md with durable project decisions. Do not store credentials or raw logs. Never automatically learn from generated output.

External token counting is opt-in: set CONTEXTPILOT_REMOTE_TOKEN_COUNT=1 and ANTHROPIC_API_KEY only if sending context to that provider is acceptable.
