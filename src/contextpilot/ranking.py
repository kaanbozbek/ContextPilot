"""Rank bounded matches by distinct task terms and filename evidence."""
from __future__ import annotations
from collections import defaultdict
from contextlib import closing
import sqlite3
import re
from pathlib import Path
from .intent import technical_terms, fold
from .common import iter_source_files, should_ignore_path, run, safe_read_text, is_git_repo
from .search import smart_search

# Question and filler words that match almost every file and only add noise.
_FILLER = {"how", "what", "why", "where", "when", "which", "who", "does", "project", "list", "file", "files",
           "reference", "references", "involved", "show", "make", "sure", "please", "code", "work", "works",
           "use", "used", "using", "all", "any", "each", "every", "into", "about", "also", "not", "don",
           "modify", "change", "explain"}
_SKIP_PREFIXES = (".ai-context/", ".claude/", ".agents/", ".github/instructions/")
_SKIP_NAMES = {"CLAUDE.md", "AGENTS.md", ".github/copilot-instructions.md"}


_BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".woff", ".woff2", ".ttf", ".zip",
           ".gz", ".lock", ".map", ".svg"}


def _skip(path: str) -> bool:
    return (path == ".git" or path.startswith(_SKIP_PREFIXES) or path in _SKIP_NAMES or ".bak." in path or "/.trash/" in path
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


def _valid(root: Path, path: str) -> bool:
    if not path or Path(path).is_absolute() or _skip(path) or should_ignore_path(path):
        return False
    try:
        file = root / path
        return (not file.is_symlink() and file.is_file()
                and file.resolve().is_relative_to(root.resolve()))
    except OSError:
        return False


def _source_order(path: str) -> tuple:
    parts = Path(path).parts
    # Tests and runnable examples rarely hold the code to change; rank them
    # after product source (they are still returned when nothing else matches).
    test = (any(p in ("tests", "test", "__tests__", "examples", "example") for p in parts)
            or Path(path).name.startswith("test_") or Path(path).stem.endswith("_test"))
    docs = Path(path).suffix.casefold() in (".md", ".rst", ".txt") or "docs" in parts
    return (docs, test, path.casefold(), path)


_CODE_SPAN = re.compile(r"`([^`\n]{1,120})`")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def _identifiers(task: str) -> list[str]:
    # Keep complete snake_case/camelCase identifiers rather than splitting
    # them into ubiquitous words such as "context", "usage", or "token".
    names = [w for w in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b", task)
             if "_" in w or re.search(r"[a-z][A-Z]", w)]
    # Code the user marked as code: `Sentinel`, `copy`, `cli_runner.invoke`,
    # `Command.main()`. Each dotted component may be the declared name.
    for span in _CODE_SPAN.findall(task):
        span = span.strip().removesuffix("()")
        if re.fullmatch(r"[A-Za-z_][\w.]*", span):
            names += [part for part in span.split(".") if _NAME.fullmatch(part)]
    # Calls written outside backticks: run_agent(), Command.main().
    for call in re.findall(r"\b([A-Za-z_][\w.]*)\(\)", task):
        names += [part for part in call.split(".") if _NAME.fullmatch(part)]
    return list(dict.fromkeys(names))[:12]


def _index_symbols(root: Path, names: list[str]) -> list[str]:
    db = root / ".ai-context" / "index.sqlite"
    if not names or not db.is_file() or db.is_symlink() or not db.resolve().is_relative_to(root.resolve()):
        return []
    variants = [v for n in names for v in (n, n + "()")]
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            rows = conn.execute(
                "SELECT DISTINCT s.file_path, s.name, f.size_bytes, f.mtime "
                "FROM symbols s JOIN files f ON s.file_path = f.path WHERE s.name IN ("
                + ",".join("?" for _ in variants) + ") LIMIT 300", variants).fetchall()
    except (sqlite3.Error, OSError):
        return []
    result = []
    for path, name, size, mtime in rows:
        if not _valid(root, path):
            continue
        try:
            stat = (root / path).stat()
            if stat.st_size != size or stat.st_mtime != mtime:
                continue
            # Validate the actual declaration, so stale metadata is only a hint.
            text = safe_read_text(root / path) or ""
            if _declares(text, name.removesuffix("()")):
                result.append(path)
        except OSError:
            continue
    return sorted(set(result), key=_source_order)


_GREP_EXCLUDES = [":!.ai-context", ":!**/.trash/**", ":!*.lock", ":!*-lock.json", ":!*-lock.yaml", ":!*.min.*",
                  ":!*.svg", ":!*.map"]


def _files_with(root: Path, term: str) -> set[str]:
    """Every tracked file containing `term` (case-insensitive). Line-capped
    search results favour whichever files are scanned first, so common words
    would otherwise only ever surface documentation."""
    if is_git_repo(root):
        try:
            result = run(["git", "grep", "-l", "-z", "-I", "-i", "-F", "-e", term, "--", ".", *_GREP_EXCLUDES], cwd=root)
            if result.returncode in (0, 1):
                return {p for p in result.stdout.split("\0") if p and _valid(root, p)}
        except OSError:
            pass
    return {m.path.replace("\\", "/") for m in smart_search(root, term, limit=60).matches
            if _valid(root, m.path.replace("\\", "/"))}


def _declaration_patterns(name: str) -> tuple[str, str]:
    pattern = (r"(?m)^\s*(?:(?:export|default|public|private|protected|static|async|abstract|final)\s+)*"
               r"(?:def|function|class|interface|type|const|let|var|func)\s+" + re.escape(name) + r"\b")
    go_method = r"(?m)^\s*func\s+\([^)]*\)\s+" + re.escape(name) + r"\s*\("
    return pattern, go_method


def _declares(text: str, name: str) -> bool:
    return any(re.search(p, text) for p in _declaration_patterns(name))


def declaration_anchor(root: Path, path: str, names: list[str]) -> tuple[int, str] | None:
    """(line number, declaration text) of the first task symbol declared in
    `path`, so agents can read around it instead of loading the whole file."""
    if not names or not _valid(root, path):
        return None
    text = safe_read_text(root / path) or ""
    best = None
    for name in names:
        for pattern in _declaration_patterns(name):
            match = re.search(pattern, text)
            # match.end() sits right after the name, on the declaration line;
            # match.start() may be an earlier blank line consumed by ^\s*.
            if match and (best is None or match.end() < best):
                best = match.end()
    if best is None:
        return None
    line = text.count("\n", 0, best) + 1
    return line, text.splitlines()[line - 1].strip()


def _symbol_evidence(root: Path, names: list[str], candidates: list[str]) -> tuple[list[str], list[str]]:
    if not names:
        return [], []
    indexed = _index_symbols(root, names)
    refs: set[str] = set(indexed)
    # A single Git query for all exact identifiers, before lexical searches.
    try:
        args = ["git", "grep", "-l", "-z", "-I", "-F"]
        for name in names:
            args += ["-e", name]
        result = run(args + ["--", "."], cwd=root)
        if result.returncode == 0:
            refs.update(result.stdout.split("\0"))
    except OSError:
        pass
    # Non-Git and untracked files: bounded fallback. An exact index hit still
    # does not suppress fresh definitions in the current working tree.
    if not refs or not is_git_repo(root):
        refs.update(candidates[:4000])
    else:
        try:
            untracked = run(["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=root)
            if untracked.returncode == 0:
                refs.update(untracked.stdout.split("\0")[:4000])
        except OSError:
            pass
    definitions = []
    references = []
    patterns = [re.compile(r"(?<!\w)" + re.escape(n) + r"(?!\w)") for n in names]
    for path in sorted(refs, key=_source_order)[:4000]:
        if not _valid(root, path):
            continue
        try:
            if (root / path).stat().st_size > 2_000_000:
                continue
        except OSError:
            continue
        text = safe_read_text(root / path) or ""
        hits = sum(bool(p.search(text)) for p in patterns)
        if not hits:
            continue
        declarations = sum(_declares(text, n) for n in names)
        if declarations:
            definitions.append((-declarations, _source_order(path), path))
        else:
            references.append((_source_order(path)[:2], -hits, path.casefold(), path))
    return ([r[-1] for r in sorted(definitions)], [r[-1] for r in sorted(references)])


def rank_files(root: Path, task: str, limit: int = 12) -> list[str]:
    if limit <= 0:
        return []
    root = root.resolve()
    candidates = [p.replace("\\", "/") for p in _filename_candidates(root)]
    explicit = []
    # Explicit paths must work beyond the bounded filename inventory.
    for value in re.findall(r"(?<![\w./-])[\w.-]+(?:/[\w.-]+)+", task.replace("\\", "/")):
        if _valid(root, value):
            explicit.append(value)
    for path in candidates:
        if _valid(root, path) and (re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w./-])", task)
                                  or ("/" in path and re.search(r"(?<![\w./-])" + re.escape(Path(path).name) + r"(?![\w./-])", task))):
            explicit.append(path)
    explicit = sorted(set(explicit), key=_source_order)
    names = _identifiers(task)
    # Plain named functions/classes can also benefit from the index.
    indexed = _index_symbols(root, names or technical_terms(task)[:8])
    definitions, references = _symbol_evidence(root, names, candidates)
    literals = re.findall(r'"([^"\n]{3,160})"|(?<!\w)' + r"'([^'\n]{3,160})'(?!\w)|\x60([^\x60\n]{3,160})\x60", task)
    literal_hits: dict[str, int] = defaultdict(int)
    for group in literals[:4]:
        phrase = next(p for p in group if p)
        # Complete, ordered file list: a line-capped parallel search returns a
        # different subset from run to run for common words.
        for path in _files_with(root, phrase):
            literal_hits[path] += 1
    # Files containing more of the quoted literals first, not alphabetical order.
    exact = sorted(literal_hits, key=lambda p: (_source_order(p)[:2], -literal_hits[p], _source_order(p)))
    # Named symbols without a declaration (constants such as NO_PROXY, or
    # attributes) still point at the code that uses them.
    if names and not (explicit or definitions or indexed):
        exact = list(dict.fromkeys([p for p in references if not any(_source_order(p)[:2])] + exact))
    strong = list(dict.fromkeys(explicit + definitions + indexed + exact))
    # A precise task does not need eight noisy filename/word matches.
    # Include bounded code references, but don't fill unused slots with docs.
    if strong and (names or explicit or exact):
        code_refs = [p for p in references if not _source_order(p)[0]]
        return list(dict.fromkeys(strong + code_refs))[:limit]

    scores = defaultdict(float)
    coverage = defaultdict(int)
    terms = [t for t in technical_terms(task) if t.casefold() not in _FILLER][:8]
    needles = [_variants(term) for term in terms]
    for path in candidates:
        if not _valid(root, path):
            continue
        words = set().union(*(_variants(w) for w in _filename_words(path)))
        matches = sum(bool(words & needle) for needle in needles)
        if matches:
            scores[path] += 2.0 * matches
    for position, term in enumerate(terms):
        paths = _files_with(root, term)
        weight = 1.0 / (1.0 + position * 0.12)
        rarity = 1.0 / max(1, len(paths)) ** 0.5
        for path in paths:
            coverage[path] += 1
            scores[path] += weight * rarity * (1 + 4 * (term.casefold() in Path(path).stem.casefold()))
    # Adjacent task words written as one phrase or identifier ("server name",
    # server_name, serverName) pinpoint code far better than either word alone.
    # Needs complete file lists (Git); a line-capped fallback would reward
    # whichever files are scanned first.
    from .bundle import exact_terms
    pairs: dict[str, set[str]] = defaultdict(set)
    for spelling in exact_terms(task) if is_git_repo(root) else []:
        words = re.findall(r"[a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", spelling).lower())
        if len(words) == 2:
            pairs[" ".join(words)].update(_files_with(root, spelling))
    for paths in pairs.values():
        for path in paths:
            scores[path] += 1.5
            coverage[path] += 1
    # A file whose content mentions several distinct task terms is stronger
    # evidence than a filename that happens to contain one of them.
    for path in scores:
        if coverage[path] > 1:
            scores[path] *= 1 + 0.5 * (coverage[path] - 1)
    wants_tests = bool(re.search(r"\b(tests?|spec|specs|examples?)\b", task, re.I))
    for path in scores:
        docs, test = _source_order(path)[:2]
        if docs:
            scores[path] *= 0.3
        elif test and not wants_tests:
            scores[path] *= 0.5
    return list(dict.fromkeys(strong + sorted(scores, key=lambda p: (-scores[p], p))))[:limit]
