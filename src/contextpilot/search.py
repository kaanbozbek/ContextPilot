"""Smart Search Wrapper: `ctxp search "<query>"` — a bounded,
ignore-aware search that prefers `rg` and falls back to a pure-Python scan,
so an agent never needs `grep -rn "." .`-style unbounded scans."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .common import (
    OPTS, command_exists, ensure_dir, iter_source_files, log_info, run, safe_read_text, should_ignore_path,
)
from .impact import suggest_search_terms
from .ownership import suggest_context_for_files

_DEFAULT_LIMIT = 50
_LARGE_MATCH_COUNT_WARN = 200


@dataclass
class SearchMatch:
    path: str
    line: int
    text: str


@dataclass
class SearchResult:
    query: str
    matches: list[SearchMatch] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    truncated: bool = False
    total_matches: int = 0


def _search_with_ripgrep(root: Path, query: str, path_filter: str | None, limit: int) -> SearchResult:
    cmd = ["rg", "--line-number", "--no-heading", "--max-count", "200", "--ignore-case", "--fixed-strings", "--", query]
    if path_filter:
        cmd.append(path_filter)
    result = run(cmd, cwd=root)
    matches: list[SearchMatch] = []
    for line in result.stdout.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        file_part, line_part, text = parts
        if not line_part.isdigit() or should_ignore_path(file_part):
            continue
        matches.append(SearchMatch(path=file_part, line=int(line_part), text=text.strip()[:200]))

    total = len(matches)
    truncated = total > limit
    matches = matches[:limit]
    files = []
    for m in matches:
        if m.path not in files:
            files.append(m.path)
    return SearchResult(query=query, matches=matches, files=files, truncated=truncated, total_matches=total)


def _search_with_python(root: Path, query: str, path_filter: str | None, limit: int) -> SearchResult:
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    matches: list[SearchMatch] = []
    total = 0
    base = (root / path_filter) if path_filter else root
    if base.is_file():
        candidates = [(base, base.relative_to(root).as_posix())]
    elif base.is_dir():
        candidates = ((fp, fp.relative_to(root).as_posix()) for fp, _ in iter_source_files(base))
    else:
        candidates = ()
    for fp, rel in candidates:
        if should_ignore_path(rel) or fp.is_symlink():
            continue
        text = safe_read_text(fp)
        if not text:
            continue
        for i, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                total += 1
                if len(matches) < limit:
                    matches.append(SearchMatch(path=rel, line=i, text=line.strip()[:200]))
    files = []
    for m in matches:
        if m.path not in files:
            files.append(m.path)
    return SearchResult(query=query, matches=matches, files=files, truncated=total > limit, total_matches=total)


def smart_search(root: Path, query: str, path_filter: str | None = None, limit: int = _DEFAULT_LIMIT) -> SearchResult:
    if not query.strip() or limit <= 0:
        return SearchResult(query=query)
    limit = min(limit, 200)
    if path_filter:
        candidate = (root / path_filter).resolve()
        try:
            path_filter = candidate.relative_to(root.resolve()).as_posix()
        except ValueError:
            raise ValueError("Search path must remain inside the project")
        if should_ignore_path(path_filter) or should_ignore_path(path_filter + "/file"):
            return SearchResult(query=query)
    if command_exists("rg"):
        return _search_with_ripgrep(root, query, path_filter, limit)
    return _search_with_python(root, query, path_filter, limit)


def _related_symbols(root: Path, query: str) -> list[str]:
    symbols_path = root / ".ai-context" / "symbols.json"
    if not symbols_path.is_file():
        return []
    try:
        data = json.loads(symbols_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    needle = query.lower()
    hits: list[str] = []
    for entry in data:
        for bucket in ("classes", "functions", "exports", "routes"):
            for name in entry.get(bucket, []):
                if needle in str(name).lower() and name not in hits:
                    hits.append(str(name))
    return hits[:15]


def render_search_results(root: Path, result: SearchResult) -> str:
    best = "\n".join(f"{i+1}. {f}" for i, f in enumerate(result.files[:10])) or "(no matches)"
    suggested_ctx = suggest_context_for_files(root, result.files)
    ctx_block = "\n".join(f"- `{c}`" for c in suggested_ctx) or "- `.ai-context/00_PROJECT_OVERVIEW.md`"
    next_searches = "\n".join(f"- `{t}`" for t in suggest_search_terms(result.query)[:8]) or "(none)"
    related = _related_symbols(root, result.query)
    related_block = ("\n".join(f"- `{r}`" for r in related)) if related else "(none — run `ctxp symbols` first)"

    risk = ""
    if result.total_matches > _LARGE_MATCH_COUNT_WARN:
        risk = f"\n**Token risk:** {result.total_matches} matches found — query is broad, consider narrowing with `--path`.\n"

    return f"""# Search Results

## Query
{result.query}
{risk}
## Best Matches
{best}

## Suggested Context Files
{ctx_block}

## Suggested Next Searches
{next_searches}

## Related Symbols
{related_block}

## Notes
Use targeted reads. Do not scan the full repository.
{"(truncated — more matches exist; narrow the query or use --limit)" if result.truncated else ""}
"""


def run_search_command(root: Path, query: str, path_filter: str | None, limit: int, as_json: bool) -> int:
    result = smart_search(root, query, path_filter, limit)

    if as_json:
        print(json.dumps({
            "query": result.query,
            "total_matches": result.total_matches,
            "truncated": result.truncated,
            "matches": [{"path": m.path, "line": m.line, "text": m.text} for m in result.matches],
        }, indent=2))
        return 0

    content = render_search_results(root, result)
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    if not OPTS.dry_run:
        (ai_dir / "search-results.md").write_text(content, encoding="utf-8")
        log_info("wrote: .ai-context/search-results.md")
    print(content)
    return 0
