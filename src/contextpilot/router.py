"""Conservative, deterministic initial-context routing; not a permission boundary."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess

from .intent import classify_intent, fold
from .ranking import _valid, _identifiers

MODES = ("auto", "bypass", "light", "deep", "classic")
_PATH = re.compile(r"(?<![\w./-])[\w.-]+(?:/[\w.-]+)+\.[A-Za-z0-9]{1,10}(?![\w./-])")
_LOCAL = re.compile(r"\b(?:fix|change|replace|update|explain|review|correct|duzelt\w*|degistir\w*|acikla\w*|incele\w*)\b")
_WIDE = re.compile(r"\b(?:across|throughout|everywhere|all|multiple|entire|global|refactor|architecture|migrat\w*|integrat\w*|dependenc\w*|callers|consumers|security|authentication|authorization|concurrency|race|deadlock|intermittent|tum|her yerde|mimari|refaktor\w*|bagimlilik\w*|guvenlik|es zamanli)\b")


@dataclass(frozen=True)
class Route:
    mode: str
    reason: str
    verified_targets: tuple[str, ...] = ()


def _definitions(root: Path, name: str) -> list[str] | None:
    # One bounded query; multiple definitions, command failures and unknown
    # languages are deliberately not treated as confident local targets.
    pattern = (r"^[[:space:]]*((export|default|public|private|protected|static|async|abstract|final)[[:space:]]+)*"
               r"(def|function|class|interface|type|const|let|var|func)[[:space:]]+"
               + re.escape(name) + r"([^[:alnum:]_]|$)")
    try:
        result = subprocess.run(["git", "grep", "-n", "-I", "-E", "-e", pattern, "--", "."],
                                cwd=root, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode not in (0, 1):
        return None
    return [line.split(":", 1)[0] for line in result.stdout.splitlines()
            if ":" in line and _valid(root, line.split(":", 1)[0])]


def route_context(root: Path, task: str, requested: str = "auto") -> Route:
    if requested not in MODES:
        raise ValueError("Invalid context mode.")
    if requested != "auto":
        return Route(requested, "manual override")
    intent = classify_intent(task)
    normalized = fold(task)
    if intent["mode"] == "deep" or _WIDE.search(normalized):
        return Route("deep", "risk or cross-cutting scope")
    if len(task) > 300 or "\n" in task or not _LOCAL.search(normalized):
        return Route("light", "scope or target not confidently localized")
    root = root.resolve()
    paths = list(dict.fromkeys(_PATH.findall(task.replace("\\", "/"))))
    # Do not infer a file target merely from a filename shared by modules.
    names = _identifiers(task)
    if len(paths) == 1 and _valid(root, paths[0]):
        # Avoid interpreting filename segments as extra symbols.
        residual = task.replace(paths[0], "").replace(paths[0].replace("/", "\\"), "")
        if not _identifiers(residual):
            return Route("bypass", "one existing explicit file; local task heuristic", (paths[0],))
    if paths or len(names) != 1:
        return Route("light", "ambiguous or missing exact target")
    definitions = _definitions(root, names[0])
    if definitions is not None and len(definitions) == 1:
        return Route("bypass", "one tracked declaration; local task heuristic", (definitions[0],))
    return Route("light", "declaration missing, duplicated, or unverified")
