"""Compare classic and selective initial context on fixed prompts, without LLMs."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import statistics
import time
from collections import Counter
from retrieval_audit import CASES
from contextpilot.router import route_context
from contextpilot.bundle import build_bundle
from contextpilot.tokens import estimate_tokens


def measure(root, task, strategy):
    start = time.perf_counter()
    route = route_context(root, task, strategy)
    bundle = "" if route.mode == "bypass" else build_bundle(root, task, "auto", context_mode=route.mode)
    elapsed = (time.perf_counter() - start) * 1000
    section = re.search(r"^## Likely Relevant Files\n(.*?)(?=^## |\Z)", bundle, re.M | re.S)
    paths = re.findall(r"^- \x60([^\x60\n]+)\x60", section.group(1), re.M) if section else []
    return {"mode": route.mode, "ms": elapsed, "bundle_tokens": estimate_tokens(bundle) if bundle else 0,
            "hints": paths, "verified_targets": list(route.verified_targets)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--target",required=True,type=Path)
    p.add_argument("--reps",type=int,default=3,choices=range(1,11))
    p.add_argument("--output",required=True,type=Path)
    a=p.parse_args()
    rows=[]
    for group,name,task,expected in CASES:
        samples={"classic":[],"auto":[]}
        for i in range(a.reps):
            for arm in (("classic","auto") if i%2==0 else ("auto","classic")):
                samples[arm].append(measure(a.target,task,arm))
        row={"task":name,"prompt":task,"expected":expected}
        for arm,rs in samples.items():
            row[arm]={"mode":rs[0]["mode"],
                      "tokens":statistics.median(r["bundle_tokens"] for r in rs),
                      "ms":round(statistics.median(r["ms"] for r in rs),3),
                      "hint_hits":min(len(set(expected)&set(r["hints"])) for r in rs),
                      "verified_target_hits":min(len(set(expected)&set(r["verified_targets"])) for r in rs),
                      "samples":rs}
        rows.append(row)
    totals={}
    for arm in ("classic","auto"):
        totals[arm]={"modes":dict(Counter(r[arm]["mode"] for r in rows)),
                     "bundle_tokens":sum(r[arm]["tokens"] for r in rows),
                     "median_ms_sum":round(sum(r[arm]["ms"] for r in rows),3),
                     "hint_hits":sum(r[arm]["hint_hits"] for r in rows),
                     "verified_target_hits":sum(r[arm]["verified_target_hits"] for r in rows)}
    data={"tasks":len(rows),"expected":sum(len(r["expected"]) for r in rows),"reps":a.reps,"totals":totals,"rows":rows,
          "note":"Bundle estimates only. Bypass sends no hints; verified targets are router evidence, not agent retrieval or task success."}
    a.output.write_text(json.dumps(data,indent=2),encoding="utf-8")
    print("ROUTER_AUDIT "+json.dumps({k:v for k,v in data.items() if k!="rows"}))
    for row in rows:
        print("ROUTER_CASE "+json.dumps({k:v if k not in ("classic","auto") else {a:b for a,b in v.items() if a!="samples"} for k,v in row.items()}))


if __name__=="__main__":
    main()
