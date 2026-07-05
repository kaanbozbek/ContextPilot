"""Context profiles: .ai-context/profiles.yaml — named sets of context
files to read (and paths to avoid) for a given kind of task. Parsed with
the same restricted-schema reader convention as ownership.py."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .common import OPTS, ensure_dir, log_info, log_ok

DEFAULT_PROFILES_YAML = """version: 1

profiles:
  default:
    read:
      - ".ai-context/00_PROJECT_OVERVIEW.md"
      - ".ai-context/latest-impact.md"
    avoid:
      - "node_modules/"
      - "dist/"
      - "build/"
      - "coverage/"

  frontend:
    read:
      - ".ai-context/00_PROJECT_OVERVIEW.md"
      - ".ai-context/modules/frontend.md"
      - ".ai-context/05_TEST_MAP.md"
    avoid:
      - "backend/"
      - "infra/"

  backend-api:
    read:
      - ".ai-context/00_PROJECT_OVERVIEW.md"
      - ".ai-context/modules/backend.md"
      - ".ai-context/03_API_MAP.md"
      - ".ai-context/06_DATABASE_MAP.md"
      - ".ai-context/05_TEST_MAP.md"
    avoid: []

  infra:
    read:
      - ".ai-context/00_PROJECT_OVERVIEW.md"
      - ".ai-context/modules/infra.md"
      - ".ai-context/04_INFRA_MAP.md"
      - ".ai-context/08_RUNTIME_MAP.md"
    avoid: []

  fullstack:
    read:
      - ".ai-context/00_PROJECT_OVERVIEW.md"
      - ".ai-context/modules/frontend.md"
      - ".ai-context/modules/backend.md"
      - ".ai-context/03_API_MAP.md"
      - ".ai-context/06_DATABASE_MAP.md"
      - ".ai-context/05_TEST_MAP.md"
    avoid: []

  ai-analysis:
    read:
      - ".ai-context/00_PROJECT_OVERVIEW.md"
      - ".ai-context/modules/ai-analysis.md"
      - ".ai-context/07_INTEGRATIONS.md"
      - ".ai-context/protected-files.md"
    avoid: []
"""


@dataclass
class Profile:
    name: str
    read: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)


def _parse_profiles_yaml(text: str) -> dict[str, Profile]:
    """Minimal parser for this file's restricted schema only — two-space
    indented profile names, each with `read:`/`avoid:` list keys."""
    profiles: dict[str, Profile] = {}
    cur_name: str | None = None
    mode: str | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        stripped = raw.strip()
        if stripped in ("version: 1", "profiles:") or stripped.startswith("version:"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 2 and stripped.endswith(":") and not stripped.startswith("-"):
            cur_name = stripped[:-1].strip()
            profiles[cur_name] = Profile(name=cur_name)
            mode = None
        elif stripped in ("read:", "avoid:") and cur_name:
            mode = stripped[:-1]
        elif stripped.startswith("- ") and cur_name and mode:
            value = stripped[2:].strip().strip('"').strip("'")
            if value:
                getattr(profiles[cur_name], mode).append(value)
    return profiles


def load_profiles(root: Path) -> dict[str, Profile]:
    path = root / ".ai-context" / "profiles.yaml"
    if not path.is_file():
        return _parse_profiles_yaml(DEFAULT_PROFILES_YAML)
    try:
        parsed = _parse_profiles_yaml(path.read_text(encoding="utf-8"))
        return parsed or _parse_profiles_yaml(DEFAULT_PROFILES_YAML)
    except OSError:
        return _parse_profiles_yaml(DEFAULT_PROFILES_YAML)


def ensure_profiles_file(root: Path) -> None:
    path = root / ".ai-context" / "profiles.yaml"
    if path.is_file():
        log_info(f"exists, left untouched: {path}")
        return
    if OPTS.dry_run:
        log_info(f"[dry-run] would create: {path}")
        return
    ensure_dir(path.parent)
    path.write_text(DEFAULT_PROFILES_YAML, encoding="utf-8")
    log_ok(f"created: {path}")


def get_profile(root: Path, name: str) -> Profile:
    profiles = load_profiles(root)
    return profiles.get(name) or profiles.get("default") or Profile(name="default")
