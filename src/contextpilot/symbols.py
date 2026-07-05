"""Symbol Extractor: `ctxp symbols` — regex/heuristic (not AST-based)
extraction of imports/classes/functions/routes per file, so an agent can
skim shape without reading full source. Deliberately simple: false
negatives are acceptable, crashing on weird syntax is not."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .common import OPTS, ensure_dir, iter_source_files, log_info, safe_read_text

_EXT_LANG = {
    ".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript",
    ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".java": "java", ".kt": "kotlin", ".go": "go",
    ".yml": "yaml", ".yaml": "yaml", ".json": "json",
}

_MAX_FILES = 1500
_LARGE_OUTPUT_FILE_THRESHOLD = 200  # files; beyond this, symbol-map.md is a summary only


@dataclass
class FileSymbols:
    path: str
    lang: str
    imports: list[str] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)


_PY_IMPORT = re.compile(r"^\s*(?:from\s+(\S+)\s+import|import\s+(\S+))", re.MULTILINE)
_PY_CLASS = re.compile(r"^\s*class\s+(\w+)", re.MULTILINE)
_PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)\s*\(", re.MULTILINE)
_PY_ROUTE = re.compile(r'@\w+\.(get|post|put|patch|delete)\(\s*["\']([^"\']+)["\']', re.IGNORECASE)

_TS_IMPORT = re.compile(r'^\s*import\s+.*?from\s+["\']([^"\']+)["\']', re.MULTILINE)
_TS_EXPORT_FN = re.compile(r'^\s*export\s+(?:default\s+)?(?:async\s+)?function\s+(\w+)', re.MULTILINE)
_TS_EXPORT_CONST = re.compile(r'^\s*export\s+(?:default\s+)?const\s+(\w+)', re.MULTILINE)
_TS_EXPORT_CLASS = re.compile(r'^\s*export\s+(?:default\s+)?class\s+(\w+)', re.MULTILINE)
_TS_HOOK = re.compile(r'\b(use[A-Z]\w*)\s*\(')
_TS_ROUTE_STR = re.compile(r'["\'](/[a-zA-Z0-9_\-{}/]+)["\']')

_JAVA_CLASS = re.compile(r'^\s*(?:public\s+)?(?:abstract\s+)?class\s+(\w+)', re.MULTILINE)
_JAVA_IFACE = re.compile(r'^\s*(?:public\s+)?interface\s+(\w+)', re.MULTILINE)
_JAVA_METHOD = re.compile(r'^\s*public\s+[\w<>\[\]]+\s+(\w+)\s*\(', re.MULTILINE)
_JAVA_ANNOTATION = re.compile(r'@(Controller|RestController|Service|Repository|Entity)\b')

_GO_PACKAGE = re.compile(r'^\s*package\s+(\w+)', re.MULTILINE)
_GO_IMPORT = re.compile(r'^\s*"([^"]+)"', re.MULTILINE)
_GO_FUNC = re.compile(r'^\s*func\s+(?:\([^)]*\)\s*)?(\w+)\s*\(', re.MULTILINE)
_GO_STRUCT = re.compile(r'^\s*type\s+(\w+)\s+struct\b', re.MULTILINE)
_GO_IFACE = re.compile(r'^\s*type\s+(\w+)\s+interface\b', re.MULTILINE)


def _extract_python(text: str) -> FileSymbols:
    fs = FileSymbols(path="", lang="python")
    for m in _PY_IMPORT.finditer(text):
        fs.imports.append(m.group(1) or m.group(2))
    fs.classes = _PY_CLASS.findall(text)
    fs.functions = [f for f in _PY_DEF.findall(text) if not f.startswith("_")]
    for method, path in _PY_ROUTE.findall(text):
        fs.routes.append(f"{method.upper()} {path}")
    return fs


def _extract_typescript(text: str) -> FileSymbols:
    fs = FileSymbols(path="", lang="typescript")
    fs.imports = _TS_IMPORT.findall(text)
    fs.exports = (
        [f"{n}()" for n in _TS_EXPORT_FN.findall(text)]
        + _TS_EXPORT_CONST.findall(text)
        + _TS_EXPORT_CLASS.findall(text)
    )
    hooks = sorted(set(_TS_HOOK.findall(text)))
    fs.functions = [h + "()" for h in hooks]
    return fs


def _extract_java(text: str) -> FileSymbols:
    fs = FileSymbols(path="", lang="java")
    fs.classes = _JAVA_CLASS.findall(text) + [f"{i} (interface)" for i in _JAVA_IFACE.findall(text)]
    fs.functions = _JAVA_METHOD.findall(text)
    fs.exports = sorted(set(_JAVA_ANNOTATION.findall(text)))
    return fs


def _extract_go(text: str) -> FileSymbols:
    fs = FileSymbols(path="", lang="go")
    pkg = _GO_PACKAGE.search(text)
    if pkg:
        fs.exports.append(f"package {pkg.group(1)}")
    fs.functions = _GO_FUNC.findall(text)
    fs.classes = _GO_STRUCT.findall(text) + [f"{i} (interface)" for i in _GO_IFACE.findall(text)]
    return fs


def _extract_yaml_json(text: str, is_json: bool) -> FileSymbols:
    fs = FileSymbols(path="", lang="json" if is_json else "yaml")
    if is_json:
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                fs.exports = list(data.keys())[:30]
        except (ValueError, TypeError):
            pass
        return fs
    top_keys = re.findall(r'^(\w[\w-]*):', text, re.MULTILINE)
    fs.exports = sorted(set(top_keys))[:30]
    if "services:" in text:
        services = re.findall(r'^\s{2}(\w[\w-]*):\s*$', text, re.MULTILINE)
        fs.classes = [f"service: {s}" for s in services]
    if re.search(r'^apiVersion:', text, re.MULTILINE):
        kind = re.search(r'^kind:\s*(\w+)', text, re.MULTILINE)
        if kind:
            fs.classes.append(f"kind: {kind.group(1)}")
    if "jobs:" in text:
        jobs = re.findall(r'^\s{2}(\w[\w-]*):\s*$', text, re.MULTILINE)
        fs.functions = [f"job: {j}" for j in jobs]
    return fs


def extract_symbols_from_file(path: Path) -> FileSymbols | None:
    lang = _EXT_LANG.get(path.suffix.lower())
    if lang is None:
        return None
    text = safe_read_text(path)
    if not text:
        return None

    if lang == "python":
        fs = _extract_python(text)
    elif lang in ("typescript", "javascript"):
        fs = _extract_typescript(text)
    elif lang in ("java", "kotlin"):
        fs = _extract_java(text)
    elif lang == "go":
        fs = _extract_go(text)
    elif lang in ("yaml", "json"):
        fs = _extract_yaml_json(text, is_json=(lang == "json"))
    else:
        return None
    return fs


def build_symbol_index(root: Path) -> list[FileSymbols]:
    results: list[FileSymbols] = []
    for fp, rel in iter_source_files(root, max_files=_MAX_FILES):
        if fp.suffix.lower() not in _EXT_LANG:
            continue
        fs = extract_symbols_from_file(fp)
        if fs is None:
            continue
        fs.path = rel
        if fs.imports or fs.exports or fs.classes or fs.functions or fs.routes:
            results.append(fs)
    return results


def _likely_purpose(fs: FileSymbols) -> str:
    if fs.routes:
        return "Backend API route handlers."
    if fs.lang == "typescript" and any("use" in f for f in fs.functions):
        return "Frontend hooks/API client."
    if fs.lang == "typescript" and fs.exports:
        return "Frontend component/module."
    if fs.classes and fs.lang == "python":
        return "Python module with class definitions."
    if fs.lang in ("yaml",) and "kind:" in " ".join(fs.classes):
        return "Kubernetes manifest."
    if fs.lang == "yaml" and any(c.startswith("service:") for c in fs.classes):
        return "Docker Compose service definition."
    return f"{fs.lang.capitalize()} source file."


def render_symbol_map(files: list[FileSymbols]) -> str:
    summarized = len(files) > _LARGE_OUTPUT_FILE_THRESHOLD
    lines = ["# Symbol Map", ""]
    if summarized:
        lines.append(
            f"{len(files)} files with symbols detected — showing a summary here. "
            "Full detail is in `.ai-context/symbols.json`."
        )
        lines.append("")
        by_lang: dict[str, int] = {}
        for fs in files:
            by_lang[fs.lang] = by_lang.get(fs.lang, 0) + 1
        for lang, count in sorted(by_lang.items(), key=lambda kv: -kv[1]):
            lines.append(f"- {lang}: {count} file(s)")
        lines.append("")
        lines.append("## Files With Routes")
        routed = [fs for fs in files if fs.routes]
        for fs in routed[:40]:
            lines.append(f"- `{fs.path}`: {', '.join(fs.routes)}")
        return "\n".join(lines) + "\n"

    for fs in files:
        lines.append(f"## {fs.path}")
        lines.append(f"Type: {fs.lang}")
        lines.append("")
        if fs.imports:
            lines.append("Imports:")
            lines += [f"- {i}" for i in fs.imports[:15]]
            lines.append("")
        if fs.exports:
            lines.append("Exports:")
            lines += [f"- {e}" for e in fs.exports[:15]]
            lines.append("")
        if fs.classes:
            lines.append("Classes:")
            lines += [f"- {c}" for c in fs.classes[:15]]
            lines.append("")
        if fs.functions:
            lines.append("Functions:")
            lines += [f"- {f}()" if not f.endswith(")") else f"- {f}" for f in fs.functions[:20]]
            lines.append("")
        if fs.routes:
            lines.append("Routes:")
            lines += [f"- {r}" for r in fs.routes]
            lines.append("")
        lines.append(f"Likely Purpose:\n{_likely_purpose(fs)}")
        lines.append("")
    return "\n".join(lines)


def run_symbols_command(root: Path) -> int:
    files = build_symbol_index(root)
    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)

    payload = [
        {
            "path": fs.path, "lang": fs.lang, "imports": fs.imports, "exports": fs.exports,
            "classes": fs.classes, "functions": fs.functions, "routes": fs.routes,
        }
        for fs in files
    ]
    if OPTS.dry_run:
        log_info(f"[dry-run] would write: .ai-context/symbols.json ({len(files)} files)")
        log_info("[dry-run] would write: .ai-context/symbol-map.md")
    else:
        (ai_dir / "symbols.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        (ai_dir / "symbol-map.md").write_text(render_symbol_map(files), encoding="utf-8")
        log_info(f"wrote: .ai-context/symbols.json ({len(files)} files)")
        log_info("wrote: .ai-context/symbol-map.md")

    routed = sum(1 for fs in files if fs.routes)
    log_info(f"Extracted symbols from {len(files)} file(s); {routed} with detected API routes.")
    return 0
