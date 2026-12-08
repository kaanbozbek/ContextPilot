"""Read-only, bounded context expansion. Return locations rather than source dumps."""
from __future__ import annotations

from pathlib import Path
from .common import should_ignore_path
from .search import smart_search


def expand_context(root: Path, query: str, path_filter: str | None = None,
                   offset: int = 0, limit: int = 5, exclude: list[str] | None = None) -> dict:
    if not isinstance(query, str) or not query.strip() or len(query) > 300:
        raise ValueError("Expansion query must contain 1–300 characters.")
    if type(offset) is not int or not 0 <= offset < 200 or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("Use offset 0–199 and limit 1–20.")
    root = root.resolve()
    ignored = set(exclude or [])
    result = smart_search(root, query, path_filter, limit=200)
    files = {}
    for hit in result.matches:
        rel = hit.path.replace("\\", "/")
        if rel in ignored or should_ignore_path(rel):
            continue
        path = root / rel
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        if rel not in files:
            files[rel] = {"path": rel, "lines": []}
        lines = files[rel]["lines"]
        if hit.line not in lines and len(lines) < 3:
            lines.append(hit.line)
    entries = list(files.values())
    page = entries[offset:offset + limit]
    next_offset = offset + len(page)
    return {"query": query, "locations": page,
            "next_offset": next_offset if next_offset < len(entries) else None,
            "search_truncated": result.truncated,
            "note": "Bounded search, not exhaustive. Read only relevant source locations; narrow the query if truncated."}
