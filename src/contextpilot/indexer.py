"""Local SQLite Index: `ctxp index` / `explain <file>` / `related
<file>` — a metadata-only index (paths, sizes, token estimates, symbols,
imports) so an agent can query file shape without a fresh repo scan every
time. Never stores full source text."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

from .classifier import classify_path
from .common import ensure_dir, iter_source_files, log_info, safe_read_text
from .ownership import load_ownership_rules, match_rule
from .symbols import extract_symbols_from_file
from .tokens import estimate_tokens

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    ext TEXT,
    size_bytes INTEGER,
    line_count INTEGER,
    estimated_tokens INTEGER,
    mtime REAL,
    sha256 TEXT,
    classification TEXT,
    module TEXT,
    context_files TEXT
);
CREATE TABLE IF NOT EXISTS symbols (
    id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL,
    symbol_type TEXT,
    name TEXT,
    line INTEGER
);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL,
    imported TEXT
);
CREATE TABLE IF NOT EXISTS ownership (
    id INTEGER PRIMARY KEY,
    pattern TEXT,
    module TEXT,
    context_files TEXT
);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_path);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_imports_file ON imports(file_path);
"""


def _index_path(root: Path) -> Path:
    return root / ".ai-context" / "index.sqlite"


def _connect(root: Path) -> sqlite3.Connection:
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    conn = sqlite3.connect(_index_path(root))
    conn.executescript(_SCHEMA)
    return conn


def _sha256(fp: Path) -> str:
    h = hashlib.sha256()
    try:
        with fp.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def build_index(root: Path) -> int:
    conn = _connect(root)
    rules = load_ownership_rules(root)
    file_count = 0

    with conn:
        from .common import should_ignore_path
        old = {row[0]: row[1:] for row in conn.execute(
            "SELECT path, size_bytes, mtime, classification, context_files FROM files")}
        for rel in old:
            if not (root / rel).is_file() or should_ignore_path(rel) or (root / rel).is_symlink():
                for table, column in (("files", "path"), ("symbols", "file_path"), ("imports", "file_path")):
                    conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (rel,))
        conn.execute("DELETE FROM ownership")

        for rule in rules:
            conn.execute(
                "INSERT INTO ownership (pattern, module, context_files) VALUES (?, ?, ?)",
                (rule.pattern, rule.module, ",".join(rule.context)),
            )

        for fp, rel in iter_source_files(root):
            try:
                stat = fp.stat()
            except OSError:
                continue

            rule = match_rule(rel, rules)
            classification = rule.module if (rule and rule.module) else classify_path(rel)
            context_files = ",".join(rule.context) if rule else ""
            signature = (stat.st_size, stat.st_mtime, classification, context_files)
            if old.get(rel) == signature:
                file_count += 1
                continue
            text = safe_read_text(fp)
            if text is None:
                continue
            for table, column in (("files", "path"), ("symbols", "file_path"), ("imports", "file_path")):
                conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (rel,))

            conn.execute(
                """INSERT INTO files (path, ext, size_bytes, line_count, estimated_tokens,
                   mtime, sha256, classification, module, context_files)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (rel, fp.suffix, stat.st_size, text.count("\n") + 1, estimate_tokens(text),
                 stat.st_mtime, _sha256(fp), classification, classification, context_files),
            )

            fs = extract_symbols_from_file(fp)
            if fs is not None:
                for name in fs.classes:
                    conn.execute("INSERT INTO symbols (file_path, symbol_type, name, line) VALUES (?, 'class', ?, 0)", (rel, name))
                for name in fs.functions:
                    conn.execute("INSERT INTO symbols (file_path, symbol_type, name, line) VALUES (?, 'function', ?, 0)", (rel, name))
                for name in fs.exports:
                    conn.execute("INSERT INTO symbols (file_path, symbol_type, name, line) VALUES (?, 'export', ?, 0)", (rel, name))
                for imp in fs.imports:
                    conn.execute("INSERT INTO imports (file_path, imported) VALUES (?, ?)", (rel, imp))

            file_count += 1

    conn.close()
    return file_count


def run_index_command(root: Path) -> int:
    count = build_index(root)
    log_info(f"wrote: .ai-context/index.sqlite ({count} files indexed)")
    return 0


def _row_to_dict(cursor: sqlite3.Cursor, row) -> dict:
    return {desc[0]: row[i] for i, desc in enumerate(cursor.description)}


def query_index_for_file(root: Path, rel_path: str) -> dict | None:
    if not _index_path(root).is_file():
        return None
    conn = sqlite3.connect(_index_path(root))
    try:
        cur = conn.execute("SELECT * FROM files WHERE path = ?", (rel_path,))
        row = cur.fetchone()
        if row is None:
            return None
        file_row = _row_to_dict(cur, row)

        symbols = conn.execute(
            "SELECT symbol_type, name FROM symbols WHERE file_path = ?", (rel_path,)
        ).fetchall()
        imports = conn.execute("SELECT imported FROM imports WHERE file_path = ?", (rel_path,)).fetchall()

        file_row["symbols"] = [{"type": t, "name": n} for t, n in symbols]
        file_row["imports"] = [i[0] for i in imports]
        return file_row
    finally:
        conn.close()


def query_related_files(root: Path, rel_path: str, limit: int = 15) -> list[str]:
    if not _index_path(root).is_file():
        return []
    conn = sqlite3.connect(_index_path(root))
    try:
        imports = [r[0] for r in conn.execute("SELECT imported FROM imports WHERE file_path = ?", (rel_path,)).fetchall()]
        symbols = [r[0] for r in conn.execute("SELECT name FROM symbols WHERE file_path = ?", (rel_path,)).fetchall()]

        related: list[str] = []
        stem = Path(rel_path).stem

        # Files importing something with the same stem (e.g. a module's consumers).
        for imp in imports:
            rows = conn.execute("SELECT DISTINCT file_path FROM imports WHERE imported LIKE ?", (f"%{Path(imp).name}%",)).fetchall()
            for (p,) in rows:
                if p != rel_path and p not in related:
                    related.append(p)

        # Files referencing one of this file's exported/class/function names.
        for name in symbols[:10]:
            rows = conn.execute(
                "SELECT DISTINCT file_path FROM symbols WHERE name = ? AND file_path != ?", (name, rel_path)
            ).fetchall()
            for (p,) in rows:
                if p not in related:
                    related.append(p)

        # Same-stem files across frontend/backend (e.g. types.ts <-> models.py naming).
        rows = conn.execute("SELECT path FROM files WHERE path != ?", (rel_path,)).fetchall()
        for (p,) in rows:
            if stem.lower() in Path(p).stem.lower() and p not in related:
                related.append(p)

        return related[:limit]
    finally:
        conn.close()


def run_explain_command(root: Path, rel_path: str) -> int:
    info = query_index_for_file(root, rel_path)
    if info is None:
        log_info(f"No index entry for '{rel_path}'. Run `ctxp index` first (or check the path is not ignored).")
        return 1

    print(f"# Explain: {rel_path}\n")
    print(f"Classification: {info['classification']}")
    print(f"Estimated tokens: ~{info['estimated_tokens']:,}")
    print(f"Lines: {info['line_count']}")
    print(f"Large file: {'yes' if info['line_count'] > 300 else 'no'}")
    if info["context_files"]:
        print("\nSuggested context files:")
        for c in info["context_files"].split(","):
            print(f"- {c}")
    if info["symbols"]:
        print("\nSymbols:")
        for s in info["symbols"][:20]:
            print(f"- {s['type']}: {s['name']}")
    if info["imports"]:
        print("\nImports:")
        for i in info["imports"][:15]:
            print(f"- {i}")

    related = query_related_files(root, rel_path)
    if related:
        print("\nRelated files:")
        for r in related:
            print(f"- {r}")

    from .impact import suggest_search_terms
    terms = suggest_search_terms(Path(rel_path).stem)
    if terms:
        print("\nRecommended searches:")
        for t in terms[:5]:
            print(f"- {t}")
    return 0


def run_related_command(root: Path, rel_path: str) -> int:
    related = query_related_files(root, rel_path)
    if not related:
        log_info(f"No related files found for '{rel_path}'. Run `ctxp index` first, or this file has no detected symbol/import overlap.")
        return 0

    print(f"# Related to: {rel_path}\n")
    for r in related:
        print(f"- {r}")

    from .ownership import suggest_context_for_files
    ctx = suggest_context_for_files(root, [rel_path] + related)
    if ctx:
        print("\nSuggested context files:")
        for c in ctx:
            print(f"- {c}")
    return 0


def query_exact_symbols(root: Path, names: list[str], limit: int = 40) -> list[tuple[str, str]]:
    """Read existing metadata only. Discard stale or unsafe index entries."""
    if not names or not _index_path(root).is_file() or _index_path(root).is_symlink():
        return []
    names = list(dict.fromkeys(names))[:30]
    from .common import should_ignore_path
    try:
        conn = sqlite3.connect(_index_path(root).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            placeholders = ",".join("?" for _ in names)
            rows = conn.execute(
                "SELECT DISTINCT s.file_path, s.name, f.size_bytes, f.mtime "
                "FROM symbols s JOIN files f ON f.path=s.file_path "
                f"WHERE s.name COLLATE NOCASE IN ({placeholders}) "
                "ORDER BY s.file_path LIMIT ?", (*names, limit * 4)).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return []
    hits = []
    for path, name, size, mtime in rows:
        fp = root / path
        if should_ignore_path(path) or fp.is_symlink() or not fp.resolve().is_relative_to(root.resolve()):
            continue
        try:
            stat = fp.stat()
        except OSError:
            continue
        if fp.is_file() and stat.st_size == size and stat.st_mtime == mtime:
            hits.append((path, name))
    return hits[:limit]
