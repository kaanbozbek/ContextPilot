"""Rank bounded matches by distinct task terms and filename evidence."""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from .intent import technical_terms
from .search import smart_search

# Question and filler words that match almost every file and only add noise.
_FILLER = {"how", "what", "why", "where", "when", "which", "who", "does", "project", "list", "file", "files",
           "reference", "references", "involved", "show", "make", "sure", "please", "code", "work", "works",
           "use", "used", "using", "all", "any", "each", "every", "into", "about", "also", "not", "don",
           "modify", "change", "explain"}
_SKIP_PREFIXES = (".ai-context/", ".claude/", ".agents/", ".github/instructions/")
_SKIP_NAMES = {"CLAUDE.md", "AGENTS.md", ".github/copilot-instructions.md"}


def _tracked_files(root: Path) -> list[str]:
    from .common import run
    try:
        result = run(["git", "ls-files"], cwd=root)
    except OSError:
        return []
    return result.stdout.splitlines() if result.returncode == 0 else []


_BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".woff", ".woff2", ".ttf", ".zip",
           ".gz", ".lock", ".map"}


def _skip(path: str) -> bool:
    return (path.startswith(_SKIP_PREFIXES) or path in _SKIP_NAMES or ".bak." in path or "/.trash/" in path
            or Path(path).suffix.casefold() in _BINARY)


def rank_files(root: Path, task: str, limit: int = 12) -> list[str]:
    """Rare terms count more than common ones (a word found in 4 files says
    more than one found in 40), and a term in the file name counts most."""
    terms = [t for t in technical_terms(task) if t.casefold() not in _FILLER][:8]
    scores: defaultdict[str, float] = defaultdict(float)
    tracked = _tracked_files(root)
    for position, term in enumerate(terms):
        weight = 1.0 / (1.0 + position * 0.12)
        files = {m.path.replace("\\", "/") for m in smart_search(root, term, limit=60).matches}
        files = {p for p in files if not _skip(p)}
        rarity = 1.0 / max(1, len(files)) ** 0.5
        for path in files:
            scores[path] += weight * rarity
        # Filename evidence uses a short stem so "score" also finds SCORING.md.
        stem = term.casefold()[:max(4, len(term) - 2)]
        named = [p for p in tracked if stem in Path(p).stem.casefold() and not _skip(p) and (root / p).is_file()]
        for path in named:
            scores[path] += weight * 1.5 / max(1, len(named)) ** 0.5
    return sorted(scores, key=lambda p: (-scores[p], p))[:limit]
