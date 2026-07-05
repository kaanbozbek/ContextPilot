"""Ownership map: .ai-context/ownership-map.yaml — maps path glob patterns
to a module name and the context files an agent should read for that
module. Deliberately parsed with a small restricted-schema reader instead
of a real YAML library, to keep this project dependency-free.

Never overwrites a user-edited ownership-map.yaml; only creates it if
missing (same convention as write_file_if_missing elsewhere)."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path

from .common import OPTS, ensure_dir, log_info, log_ok

DEFAULT_OWNERSHIP_YAML = """version: 1

rules:
  - pattern: "frontend/src/components/**"
    module: "frontend-ui"
    context:
      - ".ai-context/modules/frontend.md"
      - ".ai-context/05_TEST_MAP.md"

  - pattern: "frontend/src/api/**"
    module: "frontend-api-client"
    context:
      - ".ai-context/modules/frontend.md"
      - ".ai-context/03_API_MAP.md"

  - pattern: "backend/**/api/**"
    module: "backend-api"
    context:
      - ".ai-context/modules/backend.md"
      - ".ai-context/03_API_MAP.md"
      - ".ai-context/06_DATABASE_MAP.md"

  - pattern: "backend/**/models/**"
    module: "backend-db"
    context:
      - ".ai-context/modules/backend.md"
      - ".ai-context/06_DATABASE_MAP.md"

  - pattern: "infra/**"
    module: "infra"
    context:
      - ".ai-context/modules/infra.md"
      - ".ai-context/04_INFRA_MAP.md"
      - ".ai-context/08_RUNTIME_MAP.md"

  - pattern: ".github/workflows/**"
    module: "ci-cd"
    context:
      - ".ai-context/04_INFRA_MAP.md"
      - ".ai-context/05_TEST_MAP.md"

  - pattern: "docker-compose*.yml"
    module: "runtime"
    context:
      - ".ai-context/08_RUNTIME_MAP.md"

  - pattern: "Dockerfile"
    module: "runtime"
    context:
      - ".ai-context/08_RUNTIME_MAP.md"
"""


@dataclass
class OwnershipRule:
    pattern: str
    module: str = ""
    context: list[str] = field(default_factory=list)


def _parse_ownership_yaml(text: str) -> list[OwnershipRule]:
    """Minimal parser for this file's restricted schema only (a flat list of
    rule dicts with pattern/module/context keys) — not a general YAML
    parser, do not reuse for arbitrary YAML."""
    rules: list[OwnershipRule] = []
    cur: OwnershipRule | None = None
    in_context = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped in ("version: 1", "rules:") or stripped.startswith("version:"):
            continue
        if stripped.startswith("- pattern:"):
            if cur is not None:
                rules.append(cur)
            value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            cur = OwnershipRule(pattern=value)
            in_context = False
        elif stripped.startswith("module:") and cur is not None:
            cur.module = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            in_context = False
        elif stripped.startswith("context:") and cur is not None:
            in_context = True
        elif stripped.startswith("- ") and cur is not None and in_context:
            cur.context.append(stripped[2:].strip().strip('"').strip("'"))
    if cur is not None:
        rules.append(cur)
    return rules


def load_ownership_rules(root: Path) -> list[OwnershipRule]:
    path = root / ".ai-context" / "ownership-map.yaml"
    if not path.is_file():
        return _parse_ownership_yaml(DEFAULT_OWNERSHIP_YAML)
    try:
        return _parse_ownership_yaml(path.read_text(encoding="utf-8"))
    except OSError:
        return _parse_ownership_yaml(DEFAULT_OWNERSHIP_YAML)


def ensure_ownership_map(root: Path) -> None:
    path = root / ".ai-context" / "ownership-map.yaml"
    if path.is_file():
        log_info(f"exists, left untouched: {path}")
        return
    if OPTS.dry_run:
        log_info(f"[dry-run] would create: {path}")
        return
    ensure_dir(path.parent)
    path.write_text(DEFAULT_OWNERSHIP_YAML, encoding="utf-8")
    log_ok(f"created: {path}")


def match_rule(path: str, rules: list[OwnershipRule]) -> OwnershipRule | None:
    p = path.replace("\\", "/")
    for rule in rules:
        pat = rule.pattern.replace("**", "*")
        if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(p, f"*/{pat}"):
            return rule
    return None


def suggest_context_for_files(root: Path, paths: list[str]) -> list[str]:
    rules = load_ownership_rules(root)
    seen: list[str] = []
    for p in paths:
        rule = match_rule(p, rules)
        if rule:
            for ctx in rule.context:
                if ctx not in seen:
                    seen.append(ctx)
    return seen
