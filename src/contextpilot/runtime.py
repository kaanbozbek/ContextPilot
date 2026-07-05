"""Runtime map: .ai-context/08_RUNTIME_MAP.md — local dev / build / test
commands, ports, and env var *names* (never values), detected from
package.json, pyproject.toml/requirements.txt, docker-compose*, Makefile,
and .env.example."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .common import _iter_files, emit_generated, ensure_dir

TODO = "TODO: Fill after project inspection."

_ENV_VAR_RE = re.compile(r"\b([A-Z][A-Z0-9_]{2,})\s*[:=]")
_PORT_RE = re.compile(r'"?(\d{2,5}):(\d{2,5})"?')


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def detect_runtime_info(root: Path) -> dict:
    info: dict = {
        "frontend_cmd": None, "backend_cmd": None, "compose": None,
        "build_cmds": [], "test_cmds": [], "ports": set(), "env_vars": set(),
    }

    # Prefer a root-level package.json, but fall back to a nested one (e.g.
    # frontend/package.json) since many repos put the frontend in a subdir.
    pkg = root / "package.json"
    if not pkg.is_file():
        pkg = next(_iter_files(root, ["package.json"], max_depth=3), pkg)
    if pkg.is_file():
        try:
            data = json.loads(_read(pkg))
            scripts = data.get("scripts") or {}
            if "dev" in scripts:
                info["frontend_cmd"] = "npm run dev"
            elif "start" in scripts:
                info["frontend_cmd"] = "npm run start"
            if "build" in scripts:
                info["build_cmds"].append("npm run build")
            if "test" in scripts:
                info["test_cmds"].append("npm test")
        except (OSError, json.JSONDecodeError):
            pass

    if (root / "pyproject.toml").is_file() or (root / "requirements.txt").is_file():
        text = _read(root / "requirements.txt") + _read(root / "pyproject.toml")
        if re.search(r"fastapi|uvicorn", text, re.IGNORECASE):
            info["backend_cmd"] = "uvicorn <module>:app --reload"
        elif re.search(r"flask", text, re.IGNORECASE):
            info["backend_cmd"] = "flask run"
        elif re.search(r"django", text, re.IGNORECASE):
            info["backend_cmd"] = "python manage.py runserver"
        info["test_cmds"].append("pytest")

    for compose_name in ("docker-compose.yml", "docker-compose.yaml", "compose.yaml", "compose.yml"):
        compose = root / compose_name
        if compose.is_file():
            info["compose"] = compose_name
            text = _read(compose)
            for m in _PORT_RE.finditer(text):
                info["ports"].add(f"{m.group(1)}:{m.group(2)}")
            for m in _ENV_VAR_RE.finditer(text):
                info["env_vars"].add(m.group(1))
            break

    env_example = root / ".env.example"
    if env_example.is_file():
        for m in _ENV_VAR_RE.finditer(_read(env_example)):
            info["env_vars"].add(m.group(1))

    makefile = root / "Makefile"
    if makefile.is_file():
        for m in re.finditer(r"^([a-zA-Z][\w-]*):", _read(makefile), re.MULTILINE):
            target = m.group(1)
            if target in ("test", "tests"):
                info["test_cmds"].append(f"make {target}")
            elif target == "build":
                info["build_cmds"].append(f"make {target}")

    return info


def content_runtime_map(root: Path) -> str:
    info = detect_runtime_info(root)
    has_signal = bool(info["frontend_cmd"] or info["backend_cmd"] or info["compose"])
    project_type = "Detected via package.json / pyproject.toml / requirements.txt / Docker Compose." if has_signal else TODO
    ports = "\n".join(f"- {p}" for p in sorted(info["ports"])) or TODO
    env_vars = "\n".join(f"- `{v}`" for v in sorted(info["env_vars"])) or TODO
    build_cmds = "\n".join(f"- `{c}`" for c in info["build_cmds"]) or TODO
    test_cmds = "\n".join(f"- `{c}`" for c in info["test_cmds"]) or TODO

    return f"""# Runtime Map

## Detected Project Type
{project_type}

## Local Development
- Frontend: {info['frontend_cmd'] or TODO}
- Backend: {info['backend_cmd'] or TODO}
- Docker Compose: {info['compose'] or TODO}

## Build Commands
{build_cmds}

## Test Commands
{test_cmds}

## Ports
{ports}

## Environment Variables
Only variable names, not values.
{env_vars}

## Startup Order
{TODO}

## Notes For AI Agents
Use this file before running the project or changing runtime/deployment behavior.
"""


def generate_runtime_map(root: Path) -> None:
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    emit_generated(ai_dir / "08_RUNTIME_MAP.md", content_runtime_map(root))
