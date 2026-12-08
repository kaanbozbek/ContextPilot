"""Dependency-aware impact heuristics shared by `refresh`, `task`, and
`pr-summary`. Deliberately simple and pattern-based — no whole-project
dependency graph is built here; this must stay cheap and safe to run on
every `refresh --quick`."""
from __future__ import annotations

import re
from pathlib import Path

from .classifier import classify_path
from .ownership import load_ownership_rules, match_rule

_IMPACT_RULES: list[tuple[re.Pattern, list[str]]] = [
    (re.compile(r"(^|/)(models?|migrations?)/"), [
        "frontend/src/api/types.ts", "frontend/src/api/hooks.ts",
        ".ai-context/03_API_MAP.md", ".ai-context/06_DATABASE_MAP.md",
    ]),
    (re.compile(r"(^|/)(api|routes?|controllers?|handlers?)/"), [
        "frontend/src/api/types.ts", "frontend/src/api/hooks.ts", ".ai-context/03_API_MAP.md",
    ]),
    (re.compile(r"frontend/.*/api/|frontend/src/api/"), [
        "frontend/src/api/hooks.ts", "frontend/src/components/", ".ai-context/03_API_MAP.md",
    ]),
    (re.compile(r"(^|/)(Dockerfile|docker-compose[^/]*\.ya?ml|compose\.ya?ml)$"), [
        ".ai-context/08_RUNTIME_MAP.md", ".ai-context/04_INFRA_MAP.md",
    ]),
    (re.compile(r"\.github/workflows/"), [
        ".ai-context/04_INFRA_MAP.md", ".ai-context/05_TEST_MAP.md",
    ]),
]

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def classify_changed_files(paths: list[str], root: Path | None = None) -> dict[str, list[str]]:
    rules = load_ownership_rules(root) if root is not None else []
    grouped: dict[str, list[str]] = {}
    for p in paths:
        rule = match_rule(p, rules) if rules else None
        kind = rule.module if (rule and rule.module) else classify_path(p)
        grouped.setdefault(kind, []).append(p)
    return grouped


def likely_impacted_files(paths: list[str]) -> list[str]:
    seen: list[str] = []
    for p in paths:
        norm = p.replace("\\", "/")
        for pattern, suggestions in _IMPACT_RULES:
            if pattern.search(norm):
                for s in suggestions:
                    if s not in seen:
                        seen.append(s)
    return seen


def suggest_search_terms(task_description: str) -> list[str]:
    words = _WORD_RE.findall(task_description)
    if not words:
        return []
    terms: list[str] = []

    def add(term: str) -> None:
        if term and term not in terms:
            terms.append(term)

    add(" ".join(words))
    add("_".join(w.lower() for w in words))
    add("".join(w.capitalize() for w in words))
    from .intent import technical_terms
    for term in technical_terms(task_description):
        add(term)
    return terms
