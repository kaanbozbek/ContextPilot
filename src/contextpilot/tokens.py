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
        "measured": measured_savings(root),
        "benchmark_quality": measured_quality(root),
    }


def _benchmark_rows(root: Path) -> list:
    """Read historical rows without trusting malformed records."""
    import json
    path = root / ".ai-context" / "benchmark.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def measured_savings(root: Path) -> dict | None:
    return summarize_benchmark(_benchmark_rows(root))


def measured_quality(root: Path) -> dict:
    return benchmark_quality(_benchmark_rows(root))


def _latest_benchmark(rows: list) -> list[dict]:
    # Never pool historical data across agents, commits or experiments.
    valid = [r for r in rows if isinstance(r, dict) and r.get("benchmark_id")]
    if not valid:
        return []
    latest = valid[-1]["benchmark_id"]
    return [r for r in valid if r["benchmark_id"] == latest]


def _known_tokens(row: dict) -> bool:
    value = row.get("total_tokens")
    return type(value) is int and value >= 0


def _passed(row: dict) -> bool:
    return (row.get("quality_status") == "passed" and row.get("exit_code") == 0
            and bool(row.get("verifier_sha256")) and row.get("verifier_exit_code") == 0
            and not row.get("permission_denied") and not row.get("unexpected_commit"))


def benchmark_quality(rows: list) -> dict:
    """All recorded attempts, including failures and missing token counters."""
    rows = _latest_benchmark(rows)
    results = {}
    for arm in ("plain", "ctxp", "policy", "fixed"):
        group = [r for r in rows if r.get("arm") == arm]
        if not group:
            continue
        passed = sum(_passed(r) for r in group)
        known = sum(r["total_tokens"] for r in group if _known_tokens(r))
        unknown = sum(not _known_tokens(r) for r in group)
        results[arm] = {"attempts": len(group), "verified_passes": passed,
                        "failed_or_unverified": len(group) - passed,
                        "known_tokens_including_failures": known, "unknown_usage": unknown,
                        "tokens_per_verified_success": round(known / passed, 1) if passed and not unknown else None}
    return results


def summarize_benchmark(rows: list) -> dict | None:
    """Conservative gate: claim savings only for the latest complete planned
    experiment, with all primary arms independently verified and measured.
    Old schema rows, incomplete pairs and unsuccessful tasks cannot qualify.
    All attempts remain visible through benchmark_quality and raw records."""
    primary = [r for r in _latest_benchmark(rows) if r.get("arm") in ("plain", "ctxp")]
    if not primary or any(r.get("schema_version") != 2 for r in primary):
        return None
    identity = ("benchmark_id", "source_commit", "agent", "model", "cli_version",
                "expected_reps", "expected_tasks")
    first = primary[0]
    if any(not first.get(k) for k in identity):
        return None
    if any(any(r.get(k) != first[k] for k in identity) for r in primary):
        return None
    reps, expected_tasks = first["expected_reps"], first["expected_tasks"]
    if type(reps) is not int or not 1 <= reps <= 20 or type(expected_tasks) is not int or expected_tasks <= 0:
        return None
    groups = {}
    for r in primary:
        if not _passed(r) or not _known_tokens(r) or not r.get("task_id") or not r.get("task"):
            return None
        groups.setdefault(r["task_id"], []).append(r)
    if len(groups) != expected_tasks or len(primary) != expected_tasks * reps * 2:
        return None
    tasks = []
    total_plain = total_ctxp = 0
    for task_id, group in groups.items():
        if len({r["verifier_sha256"] for r in group}) != 1 or len({r["task"] for r in group}) != 1:
            return None
        pairs = {(r.get("rep"), r["arm"]) for r in group}
        if len(group) != 2 * reps or pairs != {(i, arm) for i in range(1, reps + 1) for arm in ("plain", "ctxp")}:
            return None
        plain = sum(r["total_tokens"] for r in group if r["arm"] == "plain")
        ctxp = sum(r["total_tokens"] for r in group if r["arm"] == "ctxp")
        if plain <= 0 or any(r["total_tokens"] <= 0 for r in group):
            return None
        total_plain += plain
        total_ctxp += ctxp
        tasks.append({"task_id": task_id, "plain_avg": round(plain / reps), "ctxp_avg": round(ctxp / reps),
                      "runs": 2 * reps, "saving_pct": round((1 - ctxp / plain) * 100, 1)})
    return {"benchmark_id": first["benchmark_id"], "source_commit": first["source_commit"],
            "model": first["model"], "agent": first["agent"], "tasks": tasks,
            "plain_avg_total": round(total_plain / reps), "ctxp_avg_total": round(total_ctxp / reps),
            "saving_pct": round((1 - total_ctxp / total_plain) * 100, 1),
            "quality": benchmark_quality(rows)}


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

    print("\nContext size compared with the repo (a size ratio, NOT measured token savings):")
    for label, key in [
        ("Typical task context vs raw repo", "reduction_typical_vs_raw_repo_pct"),
        ("Typical task context vs Repomix", "reduction_typical_vs_repomix_pct"),
        ("Full package vs raw repo", "reduction_full_vs_raw_repo_pct"),
        ("Full package vs Repomix", "reduction_full_vs_repomix_pct"),
    ]:
        val = report[key]
        if val is not None:
            print(f"  {label + ':':<34} {val}% smaller")

    measured = report["measured"]
    if report["benchmark_quality"]:
        print("\nLatest benchmark attempts (including failed or unverified runs):")
        print(json.dumps(report["benchmark_quality"], indent=2))
    print("\nMeasured agent token use (ctxp benchmark; total tokens incl. subagents and cache):")
    if measured:
        for task in measured["tasks"]:
            print(f"  {task['task_id']:<24} plain {task['plain_avg']:>9,}  ctxp {task['ctxp_avg']:>9,}  "
                  f"{task['saving_pct']:+.1f}% saved  ({task['runs']} runs)")
        verdict = "saved" if measured["saving_pct"] >= 0 else "MORE than plain"
        print(f"  {'Overall':<24} plain {measured['plain_avg_total']:>9,}  ctxp {measured['ctxp_avg_total']:>9,}  "
              f"{abs(measured['saving_pct']):.1f}% {verdict}")
    else:
        print("  (no complete quality-verified benchmark; historical/unverified results are excluded)")

    log_info("\n'Typical single task' is the number that matters day-to-day — it's what AGENTS.md")
    log_info("actually tells an agent to read before coding. 'Full package' is the ceiling if")
    log_info("something read literally everything we generated (rare). Neither includes the")
    log_info("actual source files a task ends up touching — those still get read on top.")
    return 0
