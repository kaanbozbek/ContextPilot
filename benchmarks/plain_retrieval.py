"""Compare ordinary targeted Git search with ContextPilot on real maintenance prompts.

No model calls. Fixed query policy and target labels; both methods see the
same historical source. Source-read size is an estimate, not agent usage.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import time
from pathlib import Path

from retrieval_audit import CASES, CURRENT, call

# Natural-language tasks have no exact symbol. Select transparent query terms
# from the original wording, not from the expected paths.
NATURAL = {
    "natural-budget": ["fast", "standard", "deep", "budget"],
    "natural-checks": ["test commands", "file changes"],
    "natural-search": ["project search", "repository"],
}


def source_order(path):
    parts = Path(path).parts
    docs = Path(path).suffix.lower() in (".md", ".rst", ".txt") or "docs" in parts
    test = "tests" in parts or Path(path).name.startswith("test_")
    return docs, test, path.casefold(), path


def grep(root, query, regex=False):
    args = ["git", "grep", "-l", "-z", "-I", "-i", "-E" if regex else "-F", "-e", query, "--", "."]
    proc = subprocess.run(args,cwd=root,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=60)
    if proc.returncode not in (0,1):
        raise RuntimeError(proc.stderr)
    return {p for p in proc.stdout.split("\0") if p and not p.startswith((".ai-context/", ".git/"))}


def plain(root, task_id, prompt):
    start = time.perf_counter()
    symbols = list(dict.fromkeys(re.findall(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b|\b_[A-Za-z][A-Za-z0-9_]+\b",prompt)))
    terms = NATURAL.get(task_id,symbols)
    if not terms:
        raise ValueError("Missing plain query terms")
    definitions = set()
    scores = {}
    for term in terms:
        if term in symbols:
            definitions.update(grep(root,r"^[[:space:]]*(async[[:space:]]+)?(def|class|func|function)[[:space:]]+"+re.escape(term)+r"([^[:alnum:]_]|$)",True))
        for path in grep(root,term):
            scores[path] = scores.get(path,0)+1
    paths = sorted(definitions,key=source_order)
    paths += [p for p in sorted(scores,key=lambda p:(-scores[p],source_order(p))) if p not in definitions]
    return {"paths":paths[:8],"ms":(time.perf_counter()-start)*1000,"queries":terms}


def read_estimate(root,paths):
    from contextpilot.tokens import estimate_tokens
    total=0
    for p in paths:
        path=root/p
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()):
            try:
                total+=estimate_tokens(path.read_text(encoding="utf-8",errors="replace"))
            except OSError:
                pass
    return total


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target",type=Path,required=True)
    parser.add_argument("--reps",type=int,default=3,choices=range(1,11))
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    root=args.target.resolve()
    rows=[]
    for group,ident,prompt,expected in CASES:
        samples={"plain":[],"ctxp":[]}
        for rep in range(args.reps):
            for arm in (("plain","ctxp") if rep%2==0 else ("ctxp","plain")):
                row=plain(root,ident,prompt) if arm=="plain" else call(CURRENT,root,prompt)
                paths=row["paths"][:8]
                row.update(paths=paths, hits=len(set(expected)&set(paths)),
                           hits_at_3=len(set(expected)&set(paths[:3])),
                           source_estimate=read_estimate(root,paths))
                samples[arm].append(row)
        summary={"group":group,"task":ident,"prompt":prompt,"expected":expected}
        for arm,rs in samples.items():
            summary[arm]={"hits":min(x["hits"] for x in rs),"hits_at_3":min(x["hits_at_3"] for x in rs),
                          "files":statistics.median(len(x["paths"]) for x in rs),
                          "ms":round(statistics.median(x["ms"] for x in rs),3),
                          "source_estimate":statistics.median(x["source_estimate"] for x in rs),
                          "bundle_estimate":statistics.median(x.get("estimated_tokens",0) for x in rs),
                          "samples":rs}
        rows.append(summary)
    totals={}
    for arm in ("plain","ctxp"):
        totals[arm]={k:round(sum(r[arm][k] for r in rows),3) for k in ("hits","hits_at_3","files","ms","source_estimate","bundle_estimate")}
        totals[arm]["complete_tasks"]=sum(r[arm]["hits"]==len(r["expected"]) for r in rows)
    result={"tasks":len(rows),"expected":sum(len(r["expected"]) for r in rows),"reps":args.reps,
            "totals":totals,"rows":rows,
            "note":"No LLM. Plain Git uses exact symbol definitions first then literal references; natural tasks use listed query terms. Both capped at eight paths. Full-file read estimates assume all suggested files are read, not actual agent behavior."}
    args.output.write_text(json.dumps(result,indent=2),encoding="utf-8")
    print("PLAIN_COMPARISON "+json.dumps({k:v for k,v in result.items() if k!="rows"}))
    for r in rows:
        print("PLAIN_CASE "+json.dumps({k:v if k not in ("plain","ctxp") else {a:b for a,b in v.items() if a!="samples"} for k,v in r.items()}))


if __name__=="__main__":
    main()
