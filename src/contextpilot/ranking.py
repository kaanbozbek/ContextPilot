"""Rank bounded matches by distinct task terms and filename evidence."""
from __future__ import annotations
from collections import defaultdict
import re
from pathlib import Path
from .intent import technical_terms, fold
from .common import iter_source_files, should_ignore_path, run
from .search import smart_search

def _filename_candidates(root: Path) -> list[str]:
    """Independent filename evidence, even if text search hit its match cap."""
    try:
        result = run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root)
        if result.returncode == 0:
            return [p for p in dict.fromkeys(result.stdout.split("\0")) if p][:4000]
    except OSError:
        pass
    return [rel for _, rel in iter_source_files(root)]


def _filename_words(path: str) -> set[str]:
    stem = Path(path).stem
    stem = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", stem)
    return {fold(w) for w in re.findall(r"[^\W_]+", stem, re.UNICODE)}


def _variants(word: str) -> set[str]:
    normalized = fold(word)
    return {normalized, normalized[:-1]} if len(normalized) > 4 and normalized.endswith("s") else {normalized}


def rank_files(root: Path, task: str, limit: int = 12) -> list[str]:
    if limit <= 0:
        return []
    scores = defaultdict(float)
    # A literal string from the task is stronger evidence than a loose word.
    # Search bounded results through the existing cross-platform wrapper.
    literals = re.findall(r'"([^"\n]{3,160})"|(?<!\w)' + r"'([^'\n]{3,160})'(?!\w)", task)
    exact = []
    for pair in literals[:4]:
        phrase = next((part for part in pair if part), "")
        for match in smart_search(root, phrase, limit=60).matches:
            path = match.path.replace("\\", "/")
            if not path.startswith(".ai-context/") and path not in exact:
                exact.append(path)
    if len(exact) >= limit:
        return exact[:limit]
    terms = technical_terms(task)[:8]
    # Whole filename words carry independent evidence. Avoid treating a
    # ubiquitous content term as stronger than a named module.
    needles = [_variants(term) for term in terms]
    for raw in _filename_candidates(root):
        path = raw.replace("\\", "/")
        file = root / path
        if should_ignore_path(path) or file.is_symlink() or not file.is_file():
            continue
        if not file.resolve().is_relative_to(root.resolve()):
            continue
        words = set().union(*(_variants(w) for w in _filename_words(path)))
        matches = sum(bool(words & needle) for needle in needles)
        if matches:
            scores[path] += 5.0 * matches
    for position, term in enumerate(terms):
        seen = set()
        for match in smart_search(root, term, limit=60).matches:
            path = match.path.replace("\\", "/")
            if path in seen or path.startswith(".ai-context/"):
                continue
            seen.add(path)
            weight = 1.0 / (1.0 + position * 0.12)
            scores[path] += weight * (1 + 4 * (term.casefold() in Path(path).stem.casefold()))
    return list(dict.fromkeys(exact + sorted(scores, key=lambda p: (-scores[p], p))))[:limit]
