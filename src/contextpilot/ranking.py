"""Rank bounded matches by distinct task terms and filename evidence."""
from __future__ import annotations
from collections import defaultdict
import re
import subprocess
from pathlib import Path
from .intent import technical_terms, fold
from .common import iter_source_files, should_ignore_path, run
from .search import smart_search

# Question and filler words that match almost every file and only add noise.
_FILLER = {"how", "what", "why", "where", "when", "which", "who", "does", "project", "list", "file", "files",
           "reference", "references", "involved", "show", "make", "sure", "please", "code", "work", "works",
           "use", "used", "using", "all", "any", "each", "every", "into", "about", "also", "not", "don",
           "modify", "change", "explain"}
_SKIP_PREFIXES = (".ai-context/", ".claude/", ".agents/", ".github/instructions/")
_SKIP_NAMES = {"CLAUDE.md", "AGENTS.md", ".github/copilot-instructions.md"}


_BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".woff", ".woff2", ".ttf", ".zip",
           ".gz", ".lock", ".map"}


def _skip(path: str) -> bool:
    return (path == ".git" or path.startswith(".git/") or path.startswith(_SKIP_PREFIXES) or path in _SKIP_NAMES or ".bak." in path or "/.trash/" in path
            or Path(path).suffix.casefold() in _BINARY)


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


def _explicit_candidates(root: Path, task: str, limit: int) -> list[str]:
    """Explicit paths and code definitions outrank lexical similarity.
    Git search is the fallback for missing or stale SQLite metadata.
    """
    identifiers = list(dict.fromkeys(re.findall(
        r"\b(?:[A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b", task)))[:20]
    paths = []
    def add(rel):
        rel = rel.replace("\\", "/")
        fp = root / rel
        if (rel not in paths and not _skip(rel) and not should_ignore_path(rel)
                and not fp.is_symlink() and fp.is_file()
                and fp.resolve().is_relative_to(root.resolve())):
            paths.append(rel)
    for word in re.findall(r"[\w./\\-]+\.[A-Za-z0-9]{1,10}", task):
        add(word)
    from .indexer import query_exact_symbols
    indexed = query_exact_symbols(root, identifiers, limit=limit * 3)
    for name in identifiers:
        for path, symbol in indexed:
            if symbol.casefold() == name.casefold():
                add(path)
        # Verify against current tracked source even when the index is partial.
        pattern = (r"^[[:space:]]*(async[[:space:]]+)?(def|class|func|function|const|interface|type)[[:space:]]+"
                   + re.escape(name) + r"([^A-Za-z0-9_]|$)")
        try:
            result = subprocess.run(["git", "grep", "-l", "-I", "-E", "-e", pattern, "--", "."],
                                    cwd=root, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=10)
            for path in result.stdout.splitlines() if result.returncode == 0 else []:
                add(path)
        except (OSError, subprocess.TimeoutExpired):
            pass
        # Cold, non-Git fallback for declarations and identifiers.
        if not any(symbol.casefold() == name.casefold() for _, symbol in indexed):
            for match in smart_search(root, name, limit=60).matches:
                if re.search(r"\b(?:def|class|func|function|const|interface|type)\s+" + re.escape(name) + r"\b", match.text):
                    add(match.path)
    return paths[:limit]


def rank_files(root: Path, task: str, limit: int = 12) -> list[str]:
    if limit <= 0:
        return []
    scores = defaultdict(float)
    explicit = _explicit_candidates(root, task, limit)
    if len(explicit) >= limit:
        return explicit[:limit]
    # A literal string from the task is stronger evidence than a loose word.
    # Search bounded results through the existing cross-platform wrapper.
    literals = re.findall(r'"([^"\n]{3,160})"|(?<!\w)' + r"'([^'\n]{3,160})'(?!\w)", task)
    exact = []
    for pair in literals[:4]:
        phrase = next((part for part in pair if part), "")
        for match in smart_search(root, phrase, limit=60).matches:
            path = match.path.replace("\\", "/")
            if not _skip(path) and not should_ignore_path(path) and path not in exact:
                exact.append(path)
    if len(set(explicit + exact)) >= limit:
        return list(dict.fromkeys(explicit + exact))[:limit]
    terms = [t for t in technical_terms(task) if t.casefold() not in _FILLER][:8]
    # Whole filename words carry independent evidence. Avoid treating a
    # ubiquitous content term as stronger than a named module.
    needles = [_variants(term) for term in terms]
    for raw in _filename_candidates(root):
        path = raw.replace("\\", "/")
        file = root / path
        if _skip(path) or should_ignore_path(path) or file.is_symlink() or not file.is_file():
            continue
        if not file.resolve().is_relative_to(root.resolve()):
            continue
        words = set().union(*(_variants(w) for w in _filename_words(path)))
        matches = sum(bool(words & needle) for needle in needles)
        if matches:
            scores[path] += 5.0 * matches
    for position, term in enumerate(terms):
        paths = {m.path.replace("\\", "/") for m in smart_search(root, term, limit=60).matches}
        paths = {p for p in paths if not _skip(p) and not should_ignore_path(p)}
        weight = 1.0 / (1.0 + position * 0.12)
        rarity = 1.0 / max(1, len(paths)) ** 0.5
        for path in paths:
            scores[path] += weight * rarity * (1 + 4 * (term.casefold() in Path(path).stem.casefold()))
    return list(dict.fromkeys(explicit + exact + sorted(scores, key=lambda p: (-scores[p], p))))[:limit]
