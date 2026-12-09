"""Provider-aware accounting and between-call token budget policy.

This is not a live provider-side token cap: the next invocation can exceed
the remaining allowance before its usage is reported.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json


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


def claude_usage(event: dict) -> dict:
    """One canonical counter set; prefer all-model usage, never silently zero
    an invalid or partial counter. Optional cache counters may be omitted."""
    models = event.get("modelUsage")
    if models is not None:
        if not isinstance(models, dict) or not models:
            return {}
        mapping = {"inputTokens": "input_tokens", "outputTokens": "output_tokens",
                   "cacheReadInputTokens": "cache_read_input_tokens",
                   "cacheCreationInputTokens": "cache_creation_input_tokens"}
        totals = {key: 0 for key in mapping.values()}
        for model in models.values():
            if not isinstance(model, dict):
                return {}
            row = {dst: model[src] for src, dst in mapping.items() if src in model}
            if token_total("claude", row) is None:
                return {}
            for key, value in row.items():
                totals[key] += value
        return totals
    usage = event.get("usage")
    return dict(usage) if isinstance(usage, dict) and token_total("claude", usage) is not None else {}


def provider_usage(agent: str, raw: str) -> dict:
    """Aggregate only complete invocation counters. One malformed Codex
    turn invalidates the invocation instead of disappearing into the sum."""
    if agent == "claude":
        try:
            event = json.loads(raw)
            if isinstance(event, dict):
                return claude_usage(event)
        except ValueError:
            pass
        for line in reversed(raw.splitlines()):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                return claude_usage(event)
        return {}
    if agent != "codex":
        return {}
    totals = {}
    seen = False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "turn.failed":
            return {}
        if event.get("type") != "turn.completed":
            continue
        seen = True
        usage = event.get("usage")
        if not isinstance(usage, dict) or token_total("codex", usage) is None:
            return {}
        for key in ("input_tokens", "output_tokens", "cached_input_tokens"):
            if key in usage:
                totals[key] = totals.get(key, 0) + usage[key]
    return totals if seen else {}


@dataclass
class TokenBudget:
    agent: str
    limit: int | None = None
    calls: list[dict] = field(default_factory=list)
    blocked: list[dict] = field(default_factory=list)

    def record(self, stage: str, usage: dict, reported_total: int | None = None) -> None:
        total = token_total(self.agent, usage)
        if reported_total is not None and total != reported_total:
            total = None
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
