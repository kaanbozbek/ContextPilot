"""Live, quality-gated maintenance benchmark against a historical buggy snapshot.

The candidate ContextPilot implementation runs from this checkout. Both arms
edit the same pinned historical source. CI verifies the independent oracles
against known-bad and minimally repaired controls without invoking any model.
Live runs require an authenticated CLI, explicit model and --execute.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

CURRENT = Path(__file__).resolve().parents[1]
PIN = "cc96c40799b4dea57e3e15a2588895fb783d6e2a"

# Each reference edit is used ONLY in oracle self-tests, never as agent input.
CASES = [
    ("zero-token", "Fix summarize_benchmark so zero and negative token counts cannot crash or distort the report. Preserve valid legacy paired results.",
     "tokens.py", """
from contextpilot.tokens import summarize_benchmark
def row(a,n):
    return {"task_id":"t","arm":a,"total_tokens":n,"exit_code":0}
for n in (0,-10):
    assert summarize_benchmark([row("plain",n),row("ctxp",1)]) is None
    assert summarize_benchmark([row("plain",100),row("ctxp",n)]) is None
assert summarize_benchmark([row("plain",100),row("ctxp",75)])["saving_pct"]==25.0
""", 'or isinstance(tokens, bool) or row.get("arm")', 'or isinstance(tokens, bool) or tokens <= 0 or row.get("arm")'),
    ("ignored-state", "Fix the disposable benchmark _reset so ignored and ordinary untracked files from earlier runs are removed and tracked files restored.",
     "benchmark.py", """
from contextpilot.benchmark import _reset
import tempfile
with tempfile.TemporaryDirectory() as d:
    root=Path(d)
    def git(*a):
        subprocess.run(["git","-c","user.name=Audit","-c","user.email=audit@example.invalid",*a],cwd=root,check=True,capture_output=True)
    git("init","-q")
    (root/".gitignore").write_text("scratch/\\n")
    (root/"app.py").write_text("original")
    git("add",".");git("commit","-qm","initial")
    (root/"scratch").mkdir();(root/"scratch"/"cache").write_text("prior")
    (root/"extra").write_text("prior")
    (root/"app.py").write_text("modified")
    _reset(root)
    assert not (root/"scratch").exists()
    assert not (root/"extra").exists()
    assert (root/"app.py").read_text()=="original"
""", '["git", "clean", "-qfd"]', '["git", "clean", "-qfdx"]'),
    ("permission-denial", "Make run_agent return nonzero when provider permission denials are reported even if the subprocess exits zero and checks are disabled. Preserve success without denials.",
     "orchestrator.py", """
from contextpilot.orchestrator import run_agent
from unittest.mock import patch
import tempfile
for denied in (False,True):
    with tempfile.TemporaryDirectory() as d:
        root=Path(d)
        raw=json.dumps({"type":"result","result":"report","session_id":"s","permission_denials":[{"tool_name":"Edit"}] if denied else [],"usage":{"input_tokens":50,"output_tokens":5}})
        with patch("contextpilot.orchestrator.build_bundle",return_value="bundle"), patch("contextpilot.orchestrator.shutil.which",return_value="claude"), patch("contextpilot.orchestrator.is_git_repo",return_value=True), patch("contextpilot.orchestrator.run",return_value=subprocess.CompletedProcess([],0,stdout="")), patch("contextpilot.orchestrator.subprocess.run",return_value=subprocess.CompletedProcess([],0,stdout=raw)):
            code=run_agent(root,"Edit app.py","claude",True,False)
        assert (code!=0)==denied
""", '(_workflow and denials)', 'denials'),
    ("partial-usage", "Fix parse_usage for Codex: reject an invocation if any turn.completed event has missing, negative or noninteger input/output counts. Preserve aggregation of valid turns.",
     "orchestrator.py", """
from contextpilot.orchestrator import parse_usage
def events(*u):
    return "\\n".join(json.dumps({"type":"turn.completed","usage":x}) for x in u)
valid={"input_tokens":100,"output_tokens":10}
for invalid in ({"input_tokens":20},{"output_tokens":1},{"input_tokens":-1,"output_tokens":1},{"input_tokens":True,"output_tokens":1}):
    assert parse_usage("codex",events(valid,invalid))=={}
assert parse_usage("codex",events(valid,{"input_tokens":20,"output_tokens":5}))=={"input_tokens":120,"output_tokens":15}
""", '                for key, value in (event.get("usage") or {}).items():',
     '                from .usage_budget import token_total\n                if not isinstance(event.get("usage"), dict) or token_total("codex", event["usage"]) is None:\n                    return {}\n                for key, value in event["usage"].items():'),
]


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120).stdout


def make_oracle(case, path):
    _, _, module, checks, _, _ = case
    prefix = """import json, subprocess, sys
from pathlib import Path
tree = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(tree / "src"))
"""
    suffix = """
# Scope check after functional checks: no unrelated modifications or no-ops.
paths = set(subprocess.check_output(["git","diff","--name-only","-z","HEAD"],cwd=tree,text=True).split("\\0"))
paths.update(subprocess.check_output(["git","ls-files","--others","--exclude-standard","-z"],cwd=tree,text=True).split("\\0"))
paths = {p for p in paths if p and not p.startswith(".ai-context/")}
assert paths == {""" + repr("src/contextpilot/" + module) + """}, paths
"""
    path.write_text(prefix + checks + suffix, encoding="utf-8")


def validate_oracles(target, scripts):
    results = []
    for case, script in zip(CASES, scripts):
        ident, _, module, _, old, new = case
        path = target / "src" / "contextpilot" / module
        source = path.read_text(encoding="utf-8")
        if source.count(old) != 1:
            raise RuntimeError("Reference repair does not match pinned source: " + ident)
        def verify():
            return subprocess.run([sys.executable, "-I", str(script), str(target)],
                                  cwd=target, capture_output=True, text=True, timeout=120)
        bad = verify()
        try:
            path.write_text(source.replace(old,new,1), encoding="utf-8")
            good = verify()
        finally:
            git(target, "checkout", "--", str(path.relative_to(target)))
        results.append({"task": ident, "unchanged_exit": bad.returncode, "reference_fix_exit": good.returncode})
        if bad.returncode == 0 or good.returncode != 0:
            raise RuntimeError(f"Invalid oracle {ident}: baseline={bad.returncode}, reference={good.returncode}\n{good.stderr[-2000:]}")
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--agent",choices=("claude","codex"),default="claude")
    p.add_argument("--model")
    p.add_argument("--reps",type=int,choices=range(1,21),default=3)
    p.add_argument("--policy-control",action="store_true")
    p.add_argument("--fixed-control",action="store_true")
    p.add_argument("--verify-only",action="store_true")
    p.add_argument("--execute",action="store_true")
    p.add_argument("--output",type=Path,default=Path("maintenance-ab-results"))
    args=p.parse_args()
    if args.execute and (not args.model or not shutil.which(args.agent)):
        p.error("--execute requires an explicit --model and installed, authenticated agent CLI")
    if args.execute and args.verify_only:
        p.error("Choose --verify-only or --execute")
    if not args.execute and not args.verify_only:
        print(json.dumps({"target_commit":PIN,"tasks":[c[0] for c in CASES],
                          "sessions":len(CASES)*args.reps*(2 + int(args.policy_control) + int(args.fixed_control)),
                          "note":"No agent invoked."},indent=2))
        return 0
    out=args.output.resolve()
    if args.execute and out.exists():
        p.error("Choose a new output directory to avoid overwriting results")
    with tempfile.TemporaryDirectory(prefix="ctxp-maintenance-") as d:
        base=Path(d)
        target=base/"target"
        # Fetch only the historical commit, not the newer branches containing
        # its fixes. A shallow source prevents accidental answer leakage via
        # ordinary Git history browsing; this is still not an OS sandbox.
        target.mkdir()
        git(target,"init","-q")
        git(target,"fetch","--depth=1","--no-tags",CURRENT.as_uri(),PIN)
        git(target,"checkout","--detach","FETCH_HEAD")
        if git(target,"rev-parse","HEAD").strip()!=PIN or git(target,"rev-list","--count","HEAD").strip()!="1":
            raise RuntimeError("Historical target is not the expected shallow commit")
        scripts=[]
        for case in CASES:
            script=base/(case[0]+".py")
            make_oracle(case,script)
            scripts.append(script)
        results=validate_oracles(target,scripts)
        print("ORACLE_SELFTEST "+json.dumps(results),flush=True)
        if args.verify_only:
            return 0
        # Use this candidate implementation, not the historical source being edited.
        sys.path.insert(0,str(CURRENT/"src"))
        os.environ["PYTHONPATH"]=str(CURRENT/"src")
        from contextpilot.benchmark import run_benchmark
        tasks=[c[1]+" Change only src/contextpilot/"+c[2]+". Do not commit or push." for c in CASES]
        code=run_benchmark(target,tasks,args.agent,args.reps,True,model=args.model,
                           verify_scripts=[str(s) for s in scripts],policy_control=args.policy_control,fixed_control=args.fixed_control)
        out.mkdir(parents=True)
        for name in ("benchmark.jsonl","benchmark"):
            src=target/".ai-context"/name
            if src.is_dir():
                shutil.copytree(src,out/name)
            elif src.is_file():
                shutil.copy2(src,out/name)
        (out/"experiment.json").write_text(json.dumps({"target_commit":PIN,
            "implementation_commit":git(CURRENT,"rev-parse","HEAD").strip(),"model":args.model,
            "agent":args.agent,"repetitions":args.reps,"policy_control":args.policy_control,"fixed_control":args.fixed_control,
            "oracles":results},indent=2),encoding="utf-8")
        print("Saved raw results to",out)
        return code


if __name__=="__main__":
    raise SystemExit(main())
