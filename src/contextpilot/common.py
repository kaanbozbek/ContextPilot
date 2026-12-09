"""Shared helpers for contextpilot: logging, safe file writes, ignore
patterns, and lightweight project-type detection.

Pure standard library — no third-party dependencies, so installs are fast
and there's nothing to conflict with in whatever environment this runs in.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

# ---------------------------------------------------------------------------
# Global run options (set once by the CLI entry point, read everywhere else)
# ---------------------------------------------------------------------------

@dataclass
class Options:
    dry_run: bool = False
    force: bool = False
    quiet: bool = False
    no_install: bool = False
    no_graphify: bool = False
    no_repomix: bool = False
    quick: bool = False
    include_diff_patch: bool = False
    diff_patch_max_lines: int = 400
    graphify_code_extensions: list[str] = field(default_factory=list)
    repomix_extra_args: list[str] = field(default_factory=list)


OPTS = Options()


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

# sys.stdout is None under pythonw.exe / gui-scripts (ctxp-ui), so guard it.
_USE_COLOR = bool(sys.stdout is not None and sys.stdout.isatty() and not os.environ.get("NO_COLOR"))

_C = {
    "reset": "\033[0m" if _USE_COLOR else "",
    "red": "\033[31m" if _USE_COLOR else "",
    "yellow": "\033[33m" if _USE_COLOR else "",
    "green": "\033[32m" if _USE_COLOR else "",
    "blue": "\033[34m" if _USE_COLOR else "",
    "dim": "\033[2m" if _USE_COLOR else "",
}


def log_info(msg: str) -> None:
    if OPTS.quiet:
        return
    print(f"{_C['blue']}[INFO ]{_C['reset']} {msg}")


def log_ok(msg: str) -> None:
    if OPTS.quiet:
        return
    print(f"{_C['green']}[ OK  ]{_C['reset']} {msg}")


def log_warn(msg: str) -> None:
    print(f"{_C['yellow']}[WARN ]{_C['reset']} {msg}", file=sys.stderr)


def log_error(msg: str) -> None:
    print(f"{_C['red']}[ERROR]{_C['reset']} {msg}", file=sys.stderr)


def log_step(msg: str) -> None:
    if OPTS.quiet:
        return
    print(f"\n{_C['dim']}==> {msg}{_C['reset']}")


def timestamp() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def timestamp_compact() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# ---------------------------------------------------------------------------
# Safe filesystem helpers (idempotent, dry-run aware, never silently clobber)
# ---------------------------------------------------------------------------

def ensure_dir(path: Path) -> None:
    if path.is_dir():
        return
    if OPTS.dry_run:
        log_info(f"[dry-run] would create directory: {path}")
        return
    path.mkdir(parents=True, exist_ok=True)
    log_ok(f"created directory: {path}")


def backup_file(path: Path) -> Path | None:
    if not path.is_file():
        return None
    bak = path.with_name(f"{path.name}.bak.{timestamp_compact()}")
    if OPTS.dry_run:
        log_info(f"[dry-run] would back up: {path.name} -> {bak.name}")
        return bak
    shutil.copy2(path, bak)
    log_info(f"backed up existing file: {path.name} -> {bak.name}")
    return bak


def write_file_if_missing(path: Path, content: str) -> None:
    """Never overwrites an existing file."""
    if path.is_file():
        log_info(f"exists, left untouched: {path}")
        return
    ensure_dir(path.parent)
    if OPTS.dry_run:
        log_info(f"[dry-run] would create file: {path}")
        return
    path.write_text(content, encoding="utf-8")
    log_ok(f"created: {path}")


def force_write_file(path: Path, content: str) -> None:
    """Overwrites, but backs up first — and skips entirely if the content
    is byte-identical to what's already there (no backup spam on repeat
    --force runs)."""
    if path.is_file():
        existing = path.read_text(encoding="utf-8")
        if existing == content:
            log_info(f"unchanged, no rewrite needed: {path}")
            return
    if OPTS.dry_run:
        log_info(f"[dry-run] would (re)write file: {path}")
        return
    if path.is_file():
        backup_file(path)
    else:
        ensure_dir(path.parent)
    path.write_text(content, encoding="utf-8")
    log_ok(f"wrote: {path}")


def emit_generated(path: Path, content: str) -> None:
    """Route to force_write_file or write_file_if_missing depending on --force."""
    if OPTS.force:
        force_write_file(path, content)
    else:
        write_file_if_missing(path, content)


def append_unique_lines(path: Path, lines: Iterable[str]) -> None:
    """Append lines to a file, skipping any that already exist verbatim.
    Creates the file if missing. Used for ignore files so re-running never
    duplicates patterns."""
    lines = [ln for ln in lines if ln.strip()]
    if not path.is_file():
        ensure_dir(path.parent)
        if OPTS.dry_run:
            log_info(f"[dry-run] would create: {path}")
            return
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log_ok(f"created: {path}")
        return

    existing = set(path.read_text(encoding="utf-8").splitlines())
    to_add = [ln for ln in lines if ln not in existing]
    if not to_add:
        log_info(f"no new lines needed in: {path}")
        return
    if OPTS.dry_run:
        for ln in to_add:
            log_info(f"[dry-run] would append to {path.name}: {ln}")
        return
    with path.open("a", encoding="utf-8") as f:
        for ln in to_add:
            f.write(ln + "\n")
    log_ok(f"merged {len(to_add)} new line(s) into: {path}")


_CONTEXTPILOT_BEGIN = "<!-- BEGIN CONTEXTPILOT MANAGED SECTION -->"
_CONTEXTPILOT_END = "<!-- END CONTEXTPILOT MANAGED SECTION -->"


def write_marked_block(path: Path, marker: str, content: str) -> None:
    """Idempotently insert/update a clearly-marked block inside a file.
    Replaces the block in place if it already exists (preserving everything
    else in the file); appends it if the file exists but lacks the block;
    creates the file with just the block if it doesn't exist yet. Skips the
    write entirely if nothing would actually change.

    Also migrates the pre-rename `ai-context:begin:*` marker (used before
    this tool was renamed to ContextPilot) in place, so upgrading an
    already-bootstrapped project doesn't leave a stale duplicate block
    behind."""
    begin = f"<!-- ctxp:begin:{marker} -->"
    end = f"<!-- ctxp:end:{marker} -->"
    legacy_begin = f"<!-- ai-context:begin:{marker} -->"
    legacy_end = f"<!-- ai-context:end:{marker} -->"
    _write_marked_block_raw(path, begin, end, content, label=f"marked block '{marker}'",
                             legacy_begin=legacy_begin, legacy_end=legacy_end)


def write_contextpilot_block(path: Path, content: str) -> None:
    """Same idempotent insert/update behavior as write_marked_block, but
    using the fixed `<!-- BEGIN/END CONTEXTPILOT MANAGED SECTION -->`
    markers requested for multi-agent integration files (AGENTS.md,
    CLAUDE.md, .github/copilot-instructions.md, ...). Kept as a distinct
    marker/section from the existing ctxp bootstrap block so both can
    coexist in the same file without clobbering each other."""
    _write_marked_block_raw(path, _CONTEXTPILOT_BEGIN, _CONTEXTPILOT_END, content, label="ContextPilot managed section")



def write_agent_policy(path: Path, marker: str, content: str) -> None:
    """Consolidate old bootstrap and integration policies into one owned block."""
    if not path.is_file():
        write_contextpilot_block(path, content)
        return
    existing = path.read_text(encoding="utf-8")
    pairs = [(_CONTEXTPILOT_BEGIN, _CONTEXTPILOT_END)]
    for prefix in ("ctxp", "ai-context"):
        pairs.append((f"<!-- {prefix}:begin:{marker} -->", f"<!-- {prefix}:end:{marker} -->"))
    pattern = re.compile("|".join(re.escape(begin) + r".*?" + re.escape(end) + r"\n?"
                                  for begin, end in pairs), re.DOTALL)
    block = f"{_CONTEXTPILOT_BEGIN}\n{content.strip()}\n{_CONTEXTPILOT_END}\n"
    matches = list(pattern.finditer(existing))
    if not matches:
        write_contextpilot_block(path, content)
        return
    first = matches[0].start()
    updated = pattern.sub(lambda match: block if match.start() == first else "", existing)
    if updated == existing:
        return
    if OPTS.dry_run:
        log_info(f"[dry-run] would consolidate ContextPilot policy in {path}")
        return
    backup_file(path)
    path.write_text(updated, encoding="utf-8")


def _write_marked_block_raw(path: Path, begin: str, end: str, content: str, label: str,
                             legacy_begin: str | None = None, legacy_end: str | None = None) -> None:
    block = f"{begin}\n{content.strip()}\n{end}\n"

    if not path.is_file():
        if OPTS.dry_run:
            log_info(f"[dry-run] would create {path} with {label}")
            return
        ensure_dir(path.parent)
        path.write_text(block, encoding="utf-8")
        log_ok(f"created: {path} ({label})")
        return

    existing = path.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", re.DOTALL)

    if not pattern.search(existing) and legacy_begin and legacy_end:
        legacy_pattern = re.compile(re.escape(legacy_begin) + r".*?" + re.escape(legacy_end) + r"\n?", re.DOTALL)
        if legacy_pattern.search(existing):
            pattern = legacy_pattern  # migrate in place instead of appending a second block

    if pattern.search(existing):
        new_content = pattern.sub(lambda _m: block, existing)
        if new_content == existing:
            log_info(f"{label} already up to date in: {path}")
            return
        if OPTS.dry_run:
            log_info(f"[dry-run] would update {label} in {path}")
            return
        backup_file(path)
        path.write_text(new_content, encoding="utf-8")
        log_ok(f"updated {label} in: {path}")
    else:
        if OPTS.dry_run:
            log_info(f"[dry-run] would append {label} to {path}")
            return
        backup_file(path)
        with path.open("a", encoding="utf-8") as f:
            if not existing.endswith("\n"):
                f.write("\n")
            f.write("\n" + block)
        log_ok(f"appended {label} to: {path}")


# ---------------------------------------------------------------------------
# Repo helpers
# ---------------------------------------------------------------------------

def run(cmd: list[str], cwd: Path | None = None, capture: bool = True) -> subprocess.CompletedProcess:
    # Never inherit stdin: under `ctxp mcp` it is the JSON-RPC stream, and tools
    # like ripgrep search a piped stdin instead of the working directory.
    return subprocess.run(
        cmd, cwd=cwd, capture_output=capture, text=True, encoding='utf-8', errors='replace',
        stdin=subprocess.DEVNULL,
    )


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def detect_repo_root(start: Path) -> Path:
    if command_exists("git"):
        try:
            result = run(["git", "rev-parse", "--show-toplevel"], cwd=start)
            if result.returncode == 0:
                return Path(result.stdout.strip())
        except OSError:
            pass
    return start


def guard_against_dangerous_root(path: Path) -> None:
    resolved = path.resolve()
    if str(resolved) == str(Path(resolved.anchor)) or resolved == Path.home().resolve():
        log_error(f"Refusing to run in '{resolved}'. Run this from inside an actual project directory.")
        sys.exit(1)


def is_git_repo(root: Path) -> bool:
    if not command_exists("git"):
        return False
    result = run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root)
    return result.returncode == 0 and result.stdout.strip() == "true"


# ---------------------------------------------------------------------------
# Ignore patterns shared by .aiignore / .repomixignore / the Graphify
# code-only copy step
# ---------------------------------------------------------------------------

IGNORE_PATTERNS: list[str] = [
    ".git/", "node_modules/", "dist/", "build/", "coverage/", ".cache/",
    ".next/", ".nuxt/", ".vite/", "target/", "vendor/", "logs/", "tmp/", "temp/",
    "*.log", "*.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb",
    "*.min.js", "*.min.css", "*.map",
    "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.ico", "*.pdf", "*.zip", "*.tar", "*.gz",
    "generated/", "openapi/generated/", "swagger/generated/",
    ".ai-context/repomix-output.xml", "graphify-out/", "graphify-out.bak.*/",
    ".venv/", "__pycache__/", "*.pyc", ".ai-context/",
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12",
    ".terraform/", "*.tfstate", "*.tfstate.backup",
]

# Directories always skipped when walking the repo (for module map, code-only
# copy, etc.) — same names as the directory-style entries above, without
# the trailing slash, for use with os.walk pruning.
_SKIP_DIR_NAMES = {
    p.rstrip("/") for p in IGNORE_PATTERNS if p.endswith("/") and "*" not in p
}

# Wildcard directory patterns (e.g. "graphify-out.bak.*/") can't live in the
# exact-match set above; matched separately with fnmatch by name.
_SKIP_DIR_GLOBS = [p.rstrip("/") for p in IGNORE_PATTERNS if p.endswith("/") and "*" in p]


def _is_skipped_dir_name(name: str) -> bool:
    if name in _SKIP_DIR_NAMES or name.startswith(".git"):
        return True
    return any(fnmatch.fnmatch(name, pat) for pat in _SKIP_DIR_GLOBS)

# Default source-code extensions used for the Graphify code-only copy.
# Deliberately conservative: config/data/markup files (.json/.yml/.md/...)
# are excluded so Graphify never classifies them as "docs" needing an LLM
# key. Override per project via .ai-context.conf: GRAPHIFY_CODE_EXTENSIONS
DEFAULT_CODE_EXTENSIONS = [
    "py", "js", "jsx", "ts", "tsx", "mjs", "cjs", "go", "rs", "java", "kt", "kts",
    "rb", "php", "c", "h", "cc", "cpp", "hpp", "cs", "swift", "m", "mm", "scala",
    "sh", "bash", "zsh", "tf",
]


# ---------------------------------------------------------------------------
# Project type / stack detection (best-effort heuristics; never invents
# details it can't infer — see content.py for the TODO fallback convention)
# ---------------------------------------------------------------------------

def _iter_files(root: Path, patterns: list[str], max_depth: int = 2):
    """Yield files under root matching any of the glob patterns, up to
    max_depth, skipping ignored directories (node_modules, .git, etc.)."""
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        depth = 0 if str(rel) == "." else len(rel.parts)
        if depth >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not _is_skipped_dir_name(d)]
        for pat in patterns:
            for fn in filenames:
                if Path(fn).match(pat):
                    yield Path(dirpath) / fn


def _manifest_exists(root: Path, *patterns: str, max_depth: int = 2) -> bool:
    return next(_iter_files(root, list(patterns), max_depth=max_depth), None) is not None


def detect_project_type(root: Path) -> list[str]:
    found: list[str] = []

    def add(t: str) -> None:
        if t not in found:
            found.append(t)

    if _manifest_exists(root, "package.json"):
        add("node")
    if _manifest_exists(root, "pyproject.toml", "requirements.txt", "setup.py"):
        add("python")
    if _manifest_exists(root, "pom.xml"):
        add("java-maven")
    if _manifest_exists(root, "build.gradle", "build.gradle.kts"):
        add("java-gradle")
    if _manifest_exists(root, "go.mod"):
        add("go")
    if _manifest_exists(root, "Cargo.toml"):
        add("rust")
    if _manifest_exists(root, "Dockerfile", "docker-compose.yml", "docker-compose.yaml"):
        add("docker")
    if _manifest_exists(root, "Chart.yaml", max_depth=3):
        add("helm")
    if _looks_like_k8s(root):
        add("k8s")
    if (root / ".github" / "workflows").is_dir() or _manifest_exists(root, ".gitlab-ci.yml", "azure-pipelines.yml"):
        add("ci")
    if _manifest_exists(root, "*.tf", max_depth=2):
        add("terraform")
    if _manifest_exists(root, "playbook.yml") or (root / "ansible").is_dir():
        add("ansible")

    return found


def _looks_like_k8s(root: Path) -> bool:
    for f in _iter_files(root, ["*.yaml", "*.yml"], max_depth=3):
        try:
            head = f.read_text(encoding="utf-8", errors="ignore")[:2000]
        except OSError:
            continue
        if re.search(r"^apiVersion:", head, re.MULTILINE):
            return True
    return False


def has_frontend(root: Path) -> bool:
    for pkg in _iter_files(root, ["package.json"], max_depth=2):
        try:
            text = pkg.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if re.search(r'"(react|vue|next|nuxt|svelte|@angular/core|vite)"', text, re.IGNORECASE):
            return True
    for d in ("frontend", "client", "web", "ui", "app"):
        if (root / d).is_dir():
            return True
    return (root / "index.html").is_file()


def has_backend(root: Path) -> bool:
    for pkg in _iter_files(root, ["package.json"], max_depth=2):
        try:
            text = pkg.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if re.search(r'"(express|fastify|koa|nestjs|@nestjs/core)"', text, re.IGNORECASE):
            return True
    for manifest in _iter_files(root, ["requirements.txt", "pyproject.toml"], max_depth=2):
        try:
            text = manifest.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if re.search(r"(fastapi|flask|django)", text, re.IGNORECASE):
            return True
    for d in ("backend", "server", "api"):
        if (root / d).is_dir():
            return True
    return (root / "pom.xml").is_file() or (root / "go.mod").is_file()


def has_infra(root: Path) -> bool:
    types = detect_project_type(root)
    return bool({"docker", "k8s", "helm", "terraform", "ansible", "ci"} & set(types))


# ---------------------------------------------------------------------------
# Per-project config: .ai-context.conf (simple KEY=value lines)
# ---------------------------------------------------------------------------

def load_project_config(root: Path) -> None:
    conf = root / ".ai-context.conf"
    if not conf.is_file():
        return
    log_info("Loading project config: .ai-context.conf")
    for line in conf.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key == "SKIP_GRAPHIFY" and value.lower() == "true":
            OPTS.no_graphify = True
        elif key == "SKIP_REPOMIX" and value.lower() == "true":
            OPTS.no_repomix = True
        elif key == "REPOMIX_EXTRA_ARGS":
            OPTS.repomix_extra_args = value.split()
        elif key == "GRAPHIFY_CODE_EXTENSIONS":
            OPTS.graphify_code_extensions = value.split()
        elif key == "INCLUDE_DIFF_PATCH" and value.lower() == "true":
            OPTS.include_diff_patch = True
        elif key == "DIFF_PATCH_MAX_LINES":
            try:
                OPTS.diff_patch_max_lines = int(value)
            except ValueError:
                pass


def apply_ci_defaults() -> None:
    if os.environ.get("CI") and os.environ.get("CONTEXTPILOT_ALLOW_INSTALL_IN_CI") != "true":
        if not OPTS.no_install:
            log_info("CI environment detected: defaulting to --no-install (set CONTEXTPILOT_ALLOW_INSTALL_IN_CI=true to override).")
            OPTS.no_install = True


# ---------------------------------------------------------------------------
# latest-impact.md — shared by bootstrap (initial population) and refresh
# ---------------------------------------------------------------------------

def update_latest_impact(root: Path) -> None:
    ai_dir = root / ".ai-context"
    path = ai_dir / "latest-impact.md"

    is_git = is_git_repo(root)
    branch = "n/a (not a git repo)"
    last_commit = "n/a"
    changed = "(none — not a git repo)"
    staged = "(none — not a git repo)"
    diff_stat = ""
    diff_patch_block = ""

    if is_git:
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root).stdout.strip() or "n/a"
        commit_res = run(["git", "rev-parse", "--short", "HEAD"], cwd=root)
        last_commit = commit_res.stdout.strip() if commit_res.returncode == 0 else "n/a (no commits yet)"
        changed = run(["git", "diff", "--name-only"], cwd=root).stdout.strip() or "(none)"
        staged = run(["git", "diff", "--cached", "--name-only"], cwd=root).stdout.strip() or "(none)"

        # Compact summary (cheap, always included) — files changed / +/- counts,
        # without the actual line-by-line content.
        stat_res = run(["git", "diff", "--stat"], cwd=root)
        diff_stat = stat_res.stdout.strip() or "(no unstaged changes)"

        # Full patch is opt-in (.ai-context.conf: INCLUDE_DIFF_PATCH=true) since
        # it can get large — the whole point of this file is to be small.
        # Truncated to DIFF_PATCH_MAX_LINES so a huge changeset can't blow up
        # the token budget this file is supposed to protect.
        if OPTS.include_diff_patch:
            patch_res = run(["git", "diff"], cwd=root)
            patch_text = patch_res.stdout
            lines = patch_text.splitlines()
            if len(lines) > OPTS.diff_patch_max_lines:
                shown = "\n".join(lines[: OPTS.diff_patch_max_lines])
                diff_patch_block = (
                    f"\n## Diff (patch, truncated to {OPTS.diff_patch_max_lines} lines)\n"
                    f"```diff\n{shown}\n```\n"
                    f"_{len(lines) - OPTS.diff_patch_max_lines} more line(s) omitted — "
                    f"run `git diff` for the full patch._\n"
                )
            elif patch_text.strip():
                diff_patch_block = f"\n## Diff (patch)\n```diff\n{patch_text.rstrip()}\n```\n"

    suggestions = ["- `.ai-context/00_PROJECT_OVERVIEW.md` (always a good starting point)"]
    all_changed_paths: list[str] = []
    if is_git:
        combined = f"{changed}\n{staged}"
        all_changed_paths = [l for l in combined.splitlines() if l.strip() and l.strip() != "(none)"]
        if re.search(r"package\.json|frontend/|client/|\.tsx?$|\.jsx?$", combined, re.MULTILINE):
            suggestions.append("- `.ai-context/modules/frontend.md`")
        if re.search(r"requirements\.txt|pyproject\.toml|backend/|server/|api/|pom\.xml|go\.mod", combined, re.MULTILINE):
            suggestions.append("- `.ai-context/modules/backend.md`")
            suggestions.append("- `.ai-context/03_API_MAP.md`")
        if re.search(r"Dockerfile|docker-compose|k8s/|helm/|\.tf$|ansible/|\.github/workflows", combined, re.MULTILINE):
            suggestions.append("- `.ai-context/modules/infra.md`")
            suggestions.append("- `.ai-context/04_INFRA_MAP.md`")

    # Lazy imports: avoids a circular import at module-load time (ownership.py
    # and impact.py both import from this module).
    classification_block = "(not a git repo, or no changed files)"
    impacted_block = "(none)"
    if all_changed_paths:
        from .impact import classify_changed_files, likely_impacted_files
        from .ownership import suggest_context_for_files

        grouped = classify_changed_files(all_changed_paths, root)
        if grouped:
            classification_block = "\n".join(f"- {kind}: {', '.join(files)}" for kind, files in grouped.items())

        for ctx in suggest_context_for_files(root, all_changed_paths):
            line = f"- `{ctx}`"
            if line not in suggestions:
                suggestions.append(line)

        impacted = likely_impacted_files(all_changed_paths)
        if impacted:
            impacted_block = "\n".join(f"- `{f}`" for f in impacted)

    content = f"""# Latest Impact

**Updated:** {timestamp()}
**Branch:** {branch}
**Last commit:** {last_commit}

## Changed files (unstaged)
```
{changed}
```

## Staged files
```
{staged}
```

## Diff stat
```
{diff_stat}
```
{diff_patch_block}
## Change Classification
{classification_block}

## Suggested context files to read next
{chr(10).join(suggestions)}

## Likely Impacted Files
{impacted_block}

## Symbol Map
{"Available: `.ai-context/symbol-map.md` (run `ctxp symbols` again after structural changes)." if (ai_dir / "symbol-map.md").is_file() else "Not generated yet — run `ctxp symbols`."}

## Notes For AI Agents
Start with this file. Then read only the relevant module context.
Do not scan the whole repository unless necessary.
"""

    ensure_dir(ai_dir)
    if OPTS.dry_run:
        log_info("[dry-run] would update: .ai-context/latest-impact.md")
        return
    path.write_text(content, encoding="utf-8")
    log_ok("updated: .ai-context/latest-impact.md")


# ---------------------------------------------------------------------------
# v3 shared helpers: binary/ignore detection, safe read/write, slugify,
# and thin git-plumbing wrappers reused by symbols/search/bundle/test_impact/
# secrets/drift/indexer instead of each module re-implementing them.
# ---------------------------------------------------------------------------

BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".tar", ".gz",
    ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mov", ".pyc", ".so", ".dll", ".exe",
    ".bin", ".map", ".db", ".sqlite", ".sqlite3", ".jar", ".class",
}


def is_binary_file(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXTS:
        return True
    try:
        with path.open("rb") as f:
            chunk = f.read(2048)
        return b"\0" in chunk
    except OSError:
        return True


def should_ignore_path(rel_path: str) -> bool:
    """rel_path should be POSIX-style, relative to the project root."""
    p = rel_path.replace("\\", "/")
    parts = p.split("/")
    if any(_is_skipped_dir_name(part) for part in parts):
        return True
    name = parts[-1]
    for pat in IGNORE_PATTERNS:
        if pat.endswith("/"):
            continue
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(p, pat):
            return True
    return False


def safe_read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None


def safe_write_text(path: Path, content: str) -> None:
    ensure_dir(path.parent)
    if OPTS.dry_run:
        log_info(f"[dry-run] would write: {path}")
        return
    path.write_text(content, encoding="utf-8")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return s or "task"


def get_git_changed_files(root: Path) -> list[str]:
    if not is_git_repo(root):
        return []
    return [l for l in run(["git", "-c", "core.quotepath=false", "diff", "--name-only", "-z"], cwd=root).stdout.split("\0") if l.strip()]


def get_git_staged_files(root: Path) -> list[str]:
    if not is_git_repo(root):
        return []
    return [l for l in run(["git", "-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z"], cwd=root).stdout.split("\0") if l.strip()]


def get_git_branch(root: Path) -> str:
    if not is_git_repo(root):
        return "n/a (not a git repo)"
    return run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root).stdout.strip() or "n/a"


def get_last_commit(root: Path) -> str:
    if not is_git_repo(root):
        return "n/a"
    res = run(["git", "rev-parse", "--short", "HEAD"], cwd=root)
    return res.stdout.strip() if res.returncode == 0 else "n/a (no commits yet)"


def iter_source_files(root: Path, max_files: int = 4000):
    """Yield (path, rel_posix) for every non-ignored, non-binary file under
    root. Capped so a single command can never accidentally walk a huge
    monorepo unbounded."""
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = [d for d in dirnames if not _is_skipped_dir_name(d)]
        for fn in filenames:
            rel = str((rel_dir / fn)) if str(rel_dir) != "." else fn
            rel = rel.replace("\\", "/")
            if should_ignore_path(rel):
                continue
            fp = Path(dirpath) / fn
            if fp.is_symlink() or is_binary_file(fp):
                continue
            yield fp, rel
            count += 1
            if count >= max_files:
                return
