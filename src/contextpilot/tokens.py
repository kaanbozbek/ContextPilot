"""Token savings measurement.

Two ways to count:
  - Heuristic (~4 chars/token): always available, zero dependencies, no
    network. Good enough for a ballpark and for comparing "before vs after"
    ratios, which is what actually matters here.
  - Exact: calls Anthropic's /v1/messages/count_tokens endpoint using the
    real Claude tokenizer, if ANTHROPIC_API_KEY is set. Implemented with
    stdlib urllib (no SDK dependency). Falls back to the heuristic silently
    if the key is missing or the call fails for any reason — this feature
    must never be required for the rest of the tool to work.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from .common import IGNORE_PATTERNS, log_info, log_warn

CHARS_PER_TOKEN = 4.0  # standard rough heuristic for English text/code
_COUNT_TOKENS_URL = "https://api.anthropic.com/v1/messages/count_tokens"
_DEFAULT_MODEL = "claude-sonnet-5"

CORE_DOCS = ["00_PROJECT_OVERVIEW.md", "latest-impact.md"]  # always read, per AGENTS.md "Before Coding"
MODULE_DOCS = ["modules/frontend.md", "modules/backend.md", "modules/infra.md", "modules/ai-analysis.md"]
REFERENCE_DOCS = ["01_ARCHITECTURE.md", "02_MODULE_MAP.md", "03_API_MAP.md", "04_INFRA_MAP.md"]
_DOC_FILES = CORE_DOCS + MODULE_DOCS + REFERENCE_DOCS  # everything, for the "full package" number


def estimate_tokens(text: str) -> int:
    return max(1, round(len(text) / CHARS_PER_TOKEN)) if text else 0


def count_tokens_exact(text: str, model: str = _DEFAULT_MODEL) -> int | None:
    """Returns an exact token count via the Anthropic API, or None if no
    API key is set or the call fails for any reason (network, auth, rate
    limit, API shape change, ...). Never raises."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": text}],
    }).encode("utf-8")
    req = urllib.request.Request(
        _COUNT_TOKENS_URL,
        data=payload,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("input_tokens")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, OSError):
        return None


def _should_skip_dir_name(name: str) -> bool:  # local alias, avoids a circular import
    return name in {p.rstrip("/") for p in IGNORE_PATTERNS if p.endswith("/") and "*" not in p} or name.startswith("graphify-out") or name == ".git"


def _walk_text_size(root: Path) -> tuple[int, int]:
    """Total character count and file count for every non-ignored,
    plausibly-text file under root (best-effort: skips anything that
    doesn't decode as UTF-8-ish text, e.g. images/binaries)."""
    total_chars = 0
    file_count = 0
    binary_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip",
                   ".tar", ".gz", ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mov",
                   ".pyc", ".so", ".dll", ".exe", ".bin", ".map"}
    import os as _os
    for dirpath, dirnames, filenames in _os.walk(root):
        dirnames[:] = [d for d in dirnames if not _should_skip_dir_name(d)]
        for fn in filenames:
            if Path(fn).suffix.lower() in binary_exts:
                continue
            fp = Path(dirpath) / fn
            try:
                total_chars += len(fp.read_text(encoding="utf-8", errors="ignore"))
                file_count += 1
            except OSError:
                continue
    return total_chars, file_count


def _read(ai_dir: Path, name: str) -> str:
    p = ai_dir / name
    return p.read_text(encoding="utf-8", errors="ignore") if p.is_file() else ""


def compute_token_report(root: Path) -> dict:
    ai_dir = root / ".ai-context"

    raw_chars, raw_files = _walk_text_size(root)
    raw_tokens = round(raw_chars / CHARS_PER_TOKEN)

    repomix_path = ai_dir / "repomix-output.xml"
    repomix_tokens = None
    repomix_chars = None
    if repomix_path.is_file():
        repomix_chars = len(repomix_path.read_text(encoding="utf-8", errors="ignore"))
        repomix_tokens = round(repomix_chars / CHARS_PER_TOKEN)

    # "Typical task": exactly what AGENTS.md's "Before Coding" section says to
    # read — 00_PROJECT_OVERVIEW.md + latest-impact.md + ONE relevant module
    # file, not all four. We don't know which module a given task needs, so
    # we use the largest module doc as a conservative (worst-case-for-a-
    # single-task) stand-in rather than summing every module.
    core_text = "".join(_read(ai_dir, name) for name in CORE_DOCS)
    module_texts = {name: _read(ai_dir, name) for name in MODULE_DOCS}
    largest_module_name, largest_module_text = max(
        module_texts.items(), key=lambda kv: len(kv[1]), default=(None, "")
    )
    bundle = _read(ai_dir, "current-bundle.md")
    typical_text = bundle or (core_text + largest_module_text)
    typical_chars = len(typical_text)
    typical_tokens_est = round(typical_chars / CHARS_PER_TOKEN)
    import os
    typical_tokens_exact = count_tokens_exact(typical_text) if typical_text and os.environ.get("CONTEXTPILOT_REMOTE_TOKEN_COUNT") == "1" else None

    # "Full package": every doc summed — the ceiling, e.g. if you deliberately
    # read everything we generated (onboarding, audit), not a single task.
    full_text = core_text + "".join(module_texts.values()) + "".join(_read(ai_dir, n) for n in REFERENCE_DOCS)
    full_chars = len(full_text)
    full_tokens_est = round(full_chars / CHARS_PER_TOKEN)

    def reduction(baseline: int | None, current: int | None) -> float | None:
        if not baseline or not current:
            return None
        return round((1 - current / baseline) * 100, 1)

    typical_shown = typical_tokens_exact or typical_tokens_est

    return {
        "raw_repo": {"files": raw_files, "chars": raw_chars, "tokens_est": raw_tokens},
        "repomix": {"chars": repomix_chars, "tokens_est": repomix_tokens} if repomix_path.is_file() else None,
        "contextpilot_typical": {
            "chars": typical_chars,
            "tokens_est": typical_tokens_est,
            "tokens_exact": typical_tokens_exact,
            "includes": ["current-bundle.md"] if bundle else CORE_DOCS + ([f"modules/{largest_module_name.split('/')[-1]}"] if largest_module_name else []),
        },
        "contextpilot_full": {"chars": full_chars, "tokens_est": full_tokens_est, "includes": _DOC_FILES},
        "reduction_typical_vs_raw_repo_pct": reduction(raw_tokens, typical_shown),
        "reduction_typical_vs_repomix_pct": reduction(repomix_tokens, typical_shown),
        "reduction_full_vs_raw_repo_pct": reduction(raw_tokens, full_tokens_est),
        "reduction_full_vs_repomix_pct": reduction(repomix_tokens, full_tokens_est),
        "exact_count_available": typical_tokens_exact is not None,
    }


def run_tokens_command(root: Path) -> int:
    report = compute_token_report(root)

    print(f"Project: {root}\n")

    raw = report["raw_repo"]
    print(f"Whole repo (raw, all text files):    ~{raw['tokens_est']:,} tokens  ({raw['files']} files, {raw['chars']:,} chars)")

    rpx = report["repomix"]
    if rpx:
        print(f"Whole repo via Repomix (compressed): ~{rpx['tokens_est']:,} tokens  ({rpx['chars']:,} chars)")
    else:
        print("Whole repo via Repomix:              (no .ai-context/repomix-output.xml yet — run bootstrap/refresh)")

    typ = report["contextpilot_typical"]
    label = "exact" if typ["tokens_exact"] is not None else "estimated, ~4 chars/token"
    shown = typ["tokens_exact"] if typ["tokens_exact"] is not None else typ["tokens_est"]
    print(f"\nEstimated initial task context (not actual agent usage): {shown:,} tokens ({label})")
    print(f"  = {' + '.join(typ['includes'])}")

    full = report["contextpilot_full"]
    print(f"\nFull .ai-context package (everything generated, e.g. onboarding): ~{full['tokens_est']:,} tokens ({full['chars']:,} chars)")

    if not report["exact_count_available"]:
        log_info("\nSet CONTEXTPILOT_REMOTE_TOKEN_COUNT=1 and ANTHROPIC_API_KEY to opt in to external token counting (real Claude tokenizer) instead of the ~4 chars/token estimate.")

    print()
    for label, key in [
        ("Typical task vs raw repo", "reduction_typical_vs_raw_repo_pct"),
        ("Typical task vs Repomix pack", "reduction_typical_vs_repomix_pct"),
        ("Full package vs raw repo", "reduction_full_vs_raw_repo_pct"),
        ("Full package vs Repomix pack", "reduction_full_vs_repomix_pct"),
    ]:
        val = report[key]
        if val is not None:
            print(f"{label + ':':<30} {val}%")

    log_info("\n'Typical single task' is the number that matters day-to-day — it's what AGENTS.md")
    log_info("actually tells an agent to read before coding. 'Full package' is the ceiling if")
    log_info("something read literally everything we generated (rare). Neither includes the")
    log_info("actual source files a task ends up touching — those still get read on top.")
    return 0
