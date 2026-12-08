"""Advisory initial context budgets, independent of provider/model usage."""
from __future__ import annotations

from dataclasses import dataclass

from .intent import classify_intent
from .tokens import estimate_tokens


@dataclass(frozen=True)
class ContextBudget:
    mode: str
    target_tokens: int
    max_files: int
    max_searches: int
    max_feedback: int
    reason: str


_LIMITS = {
    "fast": (450, 3, 3, 1),
    "standard": (900, 8, 5, 2),
    "deep": (1600, 16, 8, 3),
}


def context_budget(task: str) -> ContextBudget:
    intent = classify_intent(task)
    mode = intent["mode"]
    return ContextBudget(mode, *_LIMITS[mode], intent["reason"])


def fit_sections(required: str, sections: list[tuple[str, list[str]]],
                 target: int) -> str:
    """Add prioritized complete entries; never truncate the request or rules.

    The budget covers the rendered bundle only, using the local estimator.
    A long original task can exceed it; in that case report the overflow.
    """
    notice = "\n_Context budget is an estimate, not an agent usage limit._\n"
    overflow = "\n_Required context exceeds the estimated target; task preserved._\n"
    if estimate_tokens(required + notice) > target:
        return required + overflow + notice
    body = required
    for title, entries in sections:
        heading = "\n## " + title + "\n"
        selected = []
        for entry in entries:
            candidate = body + heading + "\n".join([*selected, entry]) + "\n"
            if estimate_tokens(candidate + notice) > target:
                # Preserve ranking order within a section.
                break
            selected.append(entry)
        if selected:
            body += heading + "\n".join(selected) + "\n"
    return body + notice
