"""Change classifier: categorizes a changed file path into a task type
(frontend-ui, backend-api, ...). MVP rule-based matching only — ownership
map rules (see ownership.py) take priority over these generic fallbacks."""
from __future__ import annotations

import re

CHANGE_TYPES: list[str] = [
    "frontend-ui", "frontend-api-client", "backend-api", "backend-db",
    "backend-service", "infra", "ci-cd", "test", "docs", "ai-analysis",
    "runtime", "unknown",
]

# Order matters: first match wins, most specific patterns first.
_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\.github/workflows/"), "ci-cd"),
    (re.compile(r"\.gitlab-ci\.yml$|azure-pipelines\.yml$"), "ci-cd"),
    (re.compile(r"(^|/)(Dockerfile|docker-compose[^/]*\.ya?ml|compose\.ya?ml)$"), "runtime"),
    (re.compile(r"(^|/)(k8s|helm|manifests|infra|terraform)/|\.tf$"), "infra"),
    (re.compile(r"(^|/)(test_|_test\.|\.test\.|\.spec\.)|(^|/)tests?/"), "test"),
    (re.compile(r"\.md$|(^|/)docs/"), "docs"),
    (re.compile(r"(^|/)(prompts?|notebooks?)/|\.ipynb$|(^|/)ai[-_]?analysis"), "ai-analysis"),
    (re.compile(r"(^|/)(models?|migrations?)/"), "backend-db"),
    (re.compile(r"(^|/)(api|routes?|controllers?|handlers?)/"), "backend-api"),
    (re.compile(r"frontend/.*/api/|frontend/src/api/"), "frontend-api-client"),
    (re.compile(r"frontend/.*/components/|\.tsx$|\.jsx$"), "frontend-ui"),
    (re.compile(r"(^|/)(services?)/.*\.py$"), "backend-service"),
    (re.compile(r"\.py$"), "backend-service"),
]


def classify_path(path: str) -> str:
    p = path.replace("\\", "/")
    for pattern, kind in _RULES:
        if pattern.search(p):
            return kind
    return "unknown"


def classify_paths(paths: list[str]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for p in paths:
        result.setdefault(classify_path(p), []).append(p)
    return result
