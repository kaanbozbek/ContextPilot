"""Test Impact Analyzer: `ctxp test-impact` — suggests which
checks/tests to run based on changed files. Never claims a test passed;
that's for the human/CI to report."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .common import (
    OPTS, ensure_dir, get_git_changed_files, get_git_staged_files, log_info,
)
from .impact import classify_changed_files


_PY_TEST = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")
_JS_TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")


def _tracked(root: Path) -> list[str]:
    from .common import run
    try:
        result = run(["git", "ls-files", "-z"], cwd=root)
        if result.returncode == 0:
            return [p for p in result.stdout.split("\0") if p]
    except OSError:
        pass
    return [p.relative_to(root).as_posix() for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts][:20000]


def _pytest_configured(root: Path) -> bool:
    if (root / "pytest.ini").is_file() or (root / "conftest.py").is_file() or (root / "tests" / "conftest.py").is_file():
        return True
    for name, marker in (("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[tool:pytest]"), ("tox.ini", "[pytest]")):
        try:
            if marker in (root / name).read_text(encoding="utf-8", errors="ignore"):
                return True
        except OSError:
            continue
    return False


def targeted_test_commands(root: Path, files: list[str], limit: int = 3) -> list[str]:
    """Commands that run only the tests for `files` (by name, then by import),
    instead of a whole suite whose output fills the agent's context."""
    tracked = _tracked(root)
    py_tests = [p for p in tracked if _PY_TEST.search(p)]
    js_tests = [p for p in tracked if _JS_TEST.search(p)]
    chosen: list[str] = []
    for source in files[:4]:
        stem = Path(source).stem
        if not stem or _PY_TEST.search(source) or _JS_TEST.search(source):
            if source in py_tests + js_tests and source not in chosen:
                chosen.append(source)  # the hint itself is a test file
            continue
        pool = py_tests if source.endswith(".py") else js_tests
        named = [t for t in pool if Path(t).stem in (f"test_{stem}", f"{stem}_test", f"test_{stem}s")
                 or Path(t).name.split(".")[0] == stem]
        importing = []
        if source.endswith(".py") and not named:
            pattern = re.compile(r"^\s*(from|import)\s+[\w.]*\b" + re.escape(stem) + r"\b", re.M)
            for test in py_tests:
                try:
                    if pattern.search((root / test).read_text(encoding="utf-8", errors="ignore")):
                        importing.append(test)
                except OSError:
                    continue
        for test in named + importing[:2]:
            if test not in chosen:
                chosen.append(test)
    chosen = chosen[:limit]
    py = [t for t in chosen if t.endswith(".py")]
    js = [t for t in chosen if not t.endswith(".py")]
    commands = []
    if py:
        uses_unittest = not _pytest_configured(root) and all(
            "unittest" in (root / t).read_text(encoding="utf-8", errors="ignore")
            and "import pytest" not in (root / t).read_text(encoding="utf-8", errors="ignore") for t in py)
        commands.append(("python -m unittest " if uses_unittest else "python -m pytest -q ") + " ".join(py))
    if js:
        try:
            script = (json.loads((root / "package.json").read_text(encoding="utf-8")).get("scripts") or {}).get("test", "")
        except (OSError, ValueError):
            script = ""
        runner = "npx vitest run" if "vitest" in script else "npx jest" if "jest" in script else None
        if runner:
            commands.append(runner + " " + " ".join(js))
    return commands


def detect_test_commands(root: Path, areas: set[str]) -> tuple[list[str], list[str]]:
    """Returns (suggested_commands, manual_checks)."""
    commands: list[str] = []
    manual: list[str] = []

    pkg = root / "package.json"
    scripts: dict[str, str] = {}
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}
        except (OSError, ValueError):
            scripts = {}

    frontend_touched = bool({"frontend-ui", "frontend-api-client"} & areas)
    backend_touched = bool({"backend-api", "backend-db", "backend-service"} & areas)
    runtime_touched = "runtime" in areas or "infra" in areas
    cicd_touched = "ci-cd" in areas

    if frontend_touched:
        for script, cmd in (("typecheck", "npm run typecheck"), ("lint", "npm run lint"),
                             ("test", "npm test"), ("build", "npm run build")):
            if script in scripts:
                commands.append(cmd)
        manual.append("Verify API response shapes match frontend types.")

    if backend_touched:
        has_tests = (root / "tests").is_dir() or list(root.glob("test_*.py")) or list(root.glob("**/test_*.py"))
        if has_tests:
            commands.append("pytest")
        req_text = ""
        for manifest in (root / "requirements.txt", root / "pyproject.toml"):
            if manifest.is_file():
                req_text += manifest.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"\bruff\b", req_text, re.IGNORECASE):
            commands.append("ruff check .")
        if re.search(r"\bmypy\b", req_text, re.IGNORECASE) or (root / "mypy.ini").is_file():
            commands.append("mypy .")
        if "backend-db" in areas:
            manual.append("Verify DB migration/model change against the API contract.")

    if runtime_touched:
        for compose_name in ("docker-compose.yml", "docker-compose.yaml"):
            if (root / compose_name).is_file():
                commands.append("docker compose config")
                break
        manual.append("Manually verify runtime/deployment behavior (do not run `docker compose down`).")

    if cicd_touched:
        manual.append("Review CI workflow syntax and confirm the related build/test job still applies.")

    # de-dup while preserving order
    seen = set()
    commands = [c for c in commands if not (c in seen or seen.add(c))]
    return commands, manual


def render_test_impact(root: Path, changed: list[str], classification: dict[str, list[str]],
                        commands: list[str], manual: list[str]) -> str:
    changed_block = "\n".join(f"- `{f}`" for f in changed) or "(no changes detected)"
    classified_block = "\n".join(f"- **{kind}**: {', '.join(files)}" for kind, files in classification.items()) or "(none classified)"
    commands_block = "\n".join(f"- `{c}`" for c in commands) or "(no specific commands suggested)"
    manual_block = "\n".join(f"- {m}" for m in manual) or "(none)"

    return f"""# Test Impact

## Changed Files
{changed_block}

## Classified Areas
{classified_block}

## Suggested Commands
{commands_block}

## Manual Checks
{manual_block}

## Notes
Do not claim tests passed unless they were actually run.
"""


def run_test_impact_command(root: Path) -> int:
    changed = list(dict.fromkeys(get_git_changed_files(root) + get_git_staged_files(root)))
    classification = classify_changed_files(changed, root)
    commands, manual = detect_test_commands(root, set(classification.keys()))
    content = render_test_impact(root, changed, classification, commands, manual)

    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    if OPTS.dry_run:
        log_info("[dry-run] would write: .ai-context/test-impact.md")
    else:
        (ai_dir / "test-impact.md").write_text(content, encoding="utf-8")
        log_info("wrote: .ai-context/test-impact.md")

    print(content)
    return 0
