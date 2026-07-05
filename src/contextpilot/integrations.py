"""Integration map: .ai-context/07_INTEGRATIONS.md — external systems
detected by keyword scan over env-like files, compose files, manifests,
and the README. Never inspects or writes secret *values*, only names of
known integrations."""
from __future__ import annotations

import re
from pathlib import Path

from .common import _iter_files, emit_generated, ensure_dir

TODO = "TODO: Fill after project inspection."

_INTEGRATION_GROUPS: dict[str, list[str]] = {
    "Observability": ["Elasticsearch", "OpenSearch", "New Relic", "Datadog", "Dynatrace", "Instana", "Prometheus", "Grafana"],
    "Databases": ["PostgreSQL", "MySQL", "MongoDB", "Redis"],
    "Messaging / Queue": ["RabbitMQ", "Kafka"],
    "AI Providers": ["OpenAI", "Anthropic", "Gemini", "LLM"],
    "Authentication": ["OAuth", "Keycloak", "JWT"],
    "Cloud": ["Azure", "AWS", "GCP"],
    "Notifications": ["Slack", "Teams", "SMTP"],
}

_ALL_KEYWORDS = [kw for kws in _INTEGRATION_GROUPS.values() for kw in kws]


def detect_integrations(root: Path) -> dict[str, list[str]]:
    found: set[str] = set()
    candidates = list(_iter_files(root, [
        ".env*", "docker-compose*.yml", "docker-compose*.yaml", "package.json",
        "requirements.txt", "pyproject.toml", "README*",
    ], max_depth=2))
    for f in candidates:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for kw in _ALL_KEYWORDS:
            if re.search(re.escape(kw), text, re.IGNORECASE):
                found.add(kw)

    grouped: dict[str, list[str]] = {}
    for group, kws in _INTEGRATION_GROUPS.items():
        matched = [kw for kw in kws if kw in found]
        if matched:
            grouped[group] = matched
    return grouped


def content_integration_map(root: Path) -> str:
    grouped = detect_integrations(root)
    all_found = sorted({kw for kws in grouped.values() for kw in kws})
    detected = "\n".join(f"- {kw}" for kw in all_found) or TODO

    def section(name: str) -> str:
        matched = grouped.get(name)
        return "\n".join(f"- {kw}" for kw in matched) if matched else TODO

    return f"""# Integration Map

## Detected Integrations
{detected}

## Observability
{section("Observability")}

## Databases
{section("Databases")}

## Messaging / Queue
{section("Messaging / Queue")}

## AI Providers
{section("AI Providers")}

## Authentication
{section("Authentication")}

## Notes For AI Agents
Do not change integration contracts, credentials, or provider-specific behavior without checking related config and API maps.
"""


def generate_integration_map(root: Path) -> None:
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    emit_generated(ai_dir / "07_INTEGRATIONS.md", content_integration_map(root))
