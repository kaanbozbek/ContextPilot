"""Blinded retrieval benchmark on real fix commits from other projects.

Replays benchmarks/data/external_fix_commits.json: for each case, the parent
of a real fix commit is searched with the commit subject as the prompt, and
the Python source files the fix changed are the targets. Compares ordinary
targeted Git search (same policy as plain_retrieval.py, extended to backticked
code and plain keywords) with this checkout's ContextPilot bundle. No model
calls; source-read sizes are estimates, not agent usage.

  python benchmarks/external_fix_commits.py --workdir /tmp/ctxp-external --output external.json
  python benchmarks/external_fix_commits.py --workdir /tmp/ctxp-external --split heldout --mode classic --output e.json

Repositories are cloned into --workdir on first use (network required).
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import time
from math import comb
from pathlib import Path

import retrieval_audit
from plain_retrieval import grep, read_estimate, source_order
from retrieval_audit import CURRENT, call

DATA = Path(__file__).resolve().parent / "data" / "external_fix_commits.json"
CAP = 8
STOP = set("""a an the and or of to in on for with without when while from into by is are be was were
not no it its this that these those as at if else than then so but can cannot could should would will
fix fixes fixed fixing bug bugs issue issues error errors make makes made use used using allow allows
correct correctly properly proper wrong incorrect handle handling case cases some more less only also
does doesn't don't do after before during being has have had all any each other same new old""".split())


def git(root, *args, check=True):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=check, timeout=1800).stdout


def identifiers(prompt):
    found = re.findall(r"`([^`]+)`", prompt)
    found += re.findall(r"\b[A-Za-z_][A-Za-z0-9]*_[A-Za-z0-9_]+\b", prompt)
    found += re.findall(r"\b[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+\b", prompt)
    found += re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\(\)", prompt)
    found += [m.split(".")[-1] for m in re.findall(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b", prompt)]
    out = []
    for f in found:
        f = f.strip().rstrip("()").split(".")[-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{2,}", f) and f not in out:
            out.append(f)
    return out


def keywords(prompt):
    words = re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", prompt)
    return list(dict.fromkeys(w for w in words if w.lower() not in STOP))


def plain(root, prompt):
    """Definitions of named symbols first, then files by number of distinct terms."""
    start = time.perf_counter()
    syms = identifiers(prompt)
    terms = syms or keywords(prompt)
    definitions, scores = set(), {}
    for term in terms:
        if term in syms:
            definitions |= grep(root, r"^[[:space:]]*(async[[:space:]]+)?(def|class)[[:space:]]+" + re.escape(term)
                                + r"([^[:alnum:]_]|$)", True)
        for path in grep(root, term):
            scores[path] = scores.get(path, 0) + 1
    paths = sorted(definitions, key=source_order)
    paths += [p for p in sorted(scores, key=lambda p: (-scores[p], source_order(p))) if p not in definitions]
    return {"paths": paths[:CAP], "ms": (time.perf_counter() - start) * 1000,
            "policy": "identifiers" if syms else "keywords"}


def score(row, expected, root):
    paths = row["paths"][:CAP]
    exp = set(expected)
    first = next((i + 1 for i, p in enumerate(paths) if p in exp), None)
    return {"paths": paths, "hits": len(exp & set(paths)), "hits_at_3": len(exp & set(paths[:3])),
            "all": exp <= set(paths), "first_rank": first, "ms": round(row["ms"], 1),
            "source_tokens": read_estimate(root, paths), "bundle_tokens": row.get("estimated_tokens", 0),
            **({"policy": row["policy"]} if "policy" in row else {})}


def sign_test(wins, losses):
    n, k = wins + losses, min(wins, losses)
    return round(min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n), 4) if n else 1.0


def summarize(rows):
    def agg(arm, subset):
        exp = sum(len(r["expected"]) for r in subset)
        rs = [r[arm] for r in subset]
        return {"cases": len(rs), "targets": exp, "recall": round(sum(x["hits"] for x in rs) / exp, 3),
                "recall_at_3": round(sum(x["hits_at_3"] for x in rs) / exp, 3),
                "all_found": sum(x["all"] for x in rs), "top1": sum(x["first_rank"] == 1 for x in rs),
                "median_ms": statistics.median(x["ms"] for x in rs),
                "median_bundle_tokens": statistics.median(x["bundle_tokens"] for x in rs)}
    groups = {"all": rows,
              "identifier_prompts": [r for r in rows if r["plain"]["policy"] == "identifiers"],
              "natural_prompts": [r for r in rows if r["plain"]["policy"] == "keywords"]}
    out = {g: {a: agg(a, rs) for a in ("plain", "ctxp")} for g, rs in groups.items() if rs}
    wins = sum(r["ctxp"]["hits"] > r["plain"]["hits"] for r in rows)
    losses = sum(r["ctxp"]["hits"] < r["plain"]["hits"] for r in rows)
    out["paired"] = {"ctxp_better": wins, "plain_better": losses, "tie": len(rows) - wins - losses,
                     "sign_test_p": sign_test(wins, losses)}
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--workdir", type=Path, required=True, help="Where repositories are cloned and reused.")
    p.add_argument("--split", choices=("all", "tuning", "heldout"), default="all")
    p.add_argument("--mode", choices=("auto", "classic"), default="auto", help="ContextPilot context mode.")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    data = json.loads(DATA.read_text(encoding="utf-8"))
    cases = [c for c in data["cases"] if args.split == "all" or c["split"] == args.split]
    retrieval_audit.WORKER = retrieval_audit.WORKER.replace('"auto"', repr(args.mode))
    workdir = args.workdir.resolve()
    rows = []
    for case in cases:
        repo = workdir / case["repo"]
        if not (repo / ".git").exists():
            repo.parent.mkdir(parents=True, exist_ok=True)
            git(workdir, "clone", "-q", "--no-checkout", case["url"], str(repo))
        if subprocess.run(["git", "cat-file", "-e", case["parent"] + "^{commit}"], cwd=repo).returncode:
            git(repo, "fetch", "-q", "origin")
        tree = workdir / (case["repo"] + "-tree")
        git(repo, "worktree", "remove", "--force", str(tree), check=False)
        git(repo, "worktree", "add", "-q", "--detach", str(tree), case["parent"])
        try:
            plain_row = score(plain(tree, case["prompt"]), case["expected"], tree)
            ctxp_row = score(call(CURRENT, tree, case["prompt"]), case["expected"], tree)
        finally:
            git(repo, "worktree", "remove", "--force", str(tree), check=False)
        rows.append({**case, "plain": plain_row, "ctxp": ctxp_row})
        print(f"{case['split']:7} {case['repo']:11} plain={plain_row['hits']}/{len(case['expected'])} "
              f"ctxp={ctxp_row['hits']}/{len(case['expected'])}  {case['prompt'][:60]}", flush=True)
    splits = {s: [r for r in rows if r["split"] == s] for s in ("tuning", "heldout")}
    summary = {"mode": args.mode, "implementation": git(CURRENT, "rev-parse", "HEAD", check=False).strip(),
               **{s: summarize(rs) for s, rs in splits.items() if rs}}
    if all(splits.values()):
        summary["all"] = summarize(rows)
    args.output.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2), encoding="utf-8")
    print("EXTERNAL_FIX_COMMITS " + json.dumps(summary))


if __name__ == "__main__":
    main()
