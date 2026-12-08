"""Provider-aware accounting and between-call token budget policy.

This is not a live provider-side token cap: the next invocation can exceed
the remaining allowance before its usage is reported.
"""
from __future__ import annotations

from dataclasses import dataclass, field


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def token_total(agent: str, usage: dict) -> int | None:
    """Count reported input + output. Codex cached input is a subset.

    Claude's cache creation/read counters are additional to input_tokens.
    Omitted optional cache counters contribute zero reported tokens; missing
    or invalid core counters make the invocation unaccountable.
    """
    if agent not in ("codex", "claude"):
        return None
    keys = ("input_tokens", "output_tokens")
    if any(not _count(usage.get(k)) for k in keys):
        return None
    if agent == "codex":
        cached = usage.get("cached_input_tokens", 0)
        if not _count(cached) or cached > usage["input_tokens"]:
            return None
    else:
        keys += ("cache_creation_input_tokens", "cache_read_input_tokens")
        if any(k in usage and not _count(usage[k]) for k in keys):
            return None
    return sum(usage.get(k, 0) for k in keys)


@dataclass
class TokenBudget:
    agent: str
    limit: int | None = None
    calls: list[dict] = field(default_factory=list)
    blocked: list[dict] = field(default_factory=list)

    def record(self, stage: str, usage: dict, reported_total: int | None = None) -> None:
        # Claude's modelUsage can include subagents absent from top-level usage.
        total = token_total(self.agent, usage)
        if self.agent == "claude" and _count(reported_total):
            total = max(total or 0, reported_total) if total is not None else None
        self.calls.append({"stage": stage, "tokens": total})

    @property
    def known(self) -> int:
        return sum(c["tokens"] for c in self.calls if c["tokens"] is not None)

    @property
    def complete(self) -> bool:
        return bool(self.calls) and all(c["tokens"] is not None for c in self.calls)

    def state(self) -> str:
        if self.limit is None:
            return "disabled"
        if self.known > self.limit:
            return "exceeded"
        if self.known == self.limit:
            return "exhausted"
        if self.calls and not self.complete:
            return "usage_unavailable"
        return "available"

    def block_reason(self, stage: str) -> str | None:
        state = self.state()
        if state in ("exceeded", "exhausted", "usage_unavailable"):
            self.blocked.append({"stage": stage, "reason": state})
            return "token_budget_" + state
        return None

    def report(self) -> dict:
        return {"limit": self.limit, "known_tokens": self.known,
                "complete": self.complete,
                "remaining": max(0, self.limit - self.known)
                if self.limit is not None and self.complete else None,
                "status": self.state(), "calls": self.calls, "blocked": self.blocked,
                "scope": "current_run_between_calls"}
