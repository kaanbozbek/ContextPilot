"""Rank bounded matches by distinct task terms and filename evidence."""
from __future__ import annotations
from collections import defaultdict
import re
from pathlib import Path
from .intent import technical_terms
from .search import smart_search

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
    for position, term in enumerate(technical_terms(task)[:8]):
        seen = set()
        for match in smart_search(root, term, limit=60).matches:
            path = match.path.replace("\\", "/")
            if path in seen or path.startswith(".ai-context/"):
                continue
            seen.add(path)
            weight = 1.0 / (1.0 + position * 0.12)
            scores[path] += weight * (1 + 4 * (term.casefold() in Path(path).stem.casefold()))
    return list(dict.fromkeys(exact + sorted(scores, key=lambda p: (-scores[p], p))))[:limit]
