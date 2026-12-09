"""Single task self-agent experiment; isolated copies, no model calls."""
from __future__ import annotations
import json, subprocess, tempfile, sys, os, shutil
from pathlib import Path
from contextpilot.router import route_context
from contextpilot.bundle import build_bundle
TASK = "Fix incorrect search truncation when one file contains more than 200 matching lines. Preserve bounded results and report whether more matches exist."
ROOT = Path(sys.argv[1]).resolve()
route = route_context(ROOT, TASK)
bundle = "" if route.mode == "bypass" else build_bundle(ROOT,TASK,"auto",context_mode=route.mode)
print("SELF_BUNDLE "+json.dumps({"task":TASK,"mode":route.mode,"bundle":bundle,"chars":len(bundle)}),flush=True)
# Actual rg executable and actual product search implementation.
CHECK = r"""
import json, tempfile
from pathlib import Path
from contextpilot.search import smart_search
with tempfile.TemporaryDirectory() as d:
    root=Path(d)
    for filter_path in (None, "."):
        for n in (199,200,201,450):
            (root/"test.txt").write_text("needle\n"*n)
            r=smart_search(root,"needle",path_filter=filter_path,limit=200)
            print(json.dumps({"path":filter_path,"matches_in_file":n,"returned":len(r.matches),"truncated":r.truncated,"total_reported":r.total_matches,"passed":len(r.matches)==min(n,200) and r.truncated==(n>200) and r.files==["test.txt"]}))
"""
for name in ("unmodified","plain_patch","assisted_patch"):
    with tempfile.TemporaryDirectory() as d:
        checkout=Path(d)/"src"
        shutil.copytree(ROOT/"src",checkout)
        file=checkout/"contextpilot"/"search.py"
        if name!="unmodified":
            text=file.read_text(encoding="utf-8")
            old='"--max-count", "200"'
            assert text.count(old)==1
            # Same fix in both arms: a sequential same-assistant experiment,
            # not independent model samples.
            text=text.replace(old,'"--max-count", str(limit + 1)')
            text=text.replace('    if path_filter:\n        cmd.append(path_filter)', '    cmd.append(path_filter or ".")',1)
            text=text.replace('file_part, line_part, text = parts','file_part, line_part, text = parts\n        file_part = Path(file_part).as_posix()',1)
            file.write_text(text,encoding="utf-8")
        result=subprocess.run([sys.executable,"-c",CHECK],env={**os.environ,"PYTHONPATH":str(checkout)},cwd=d,capture_output=True,text=True,check=True)
        rows=[json.loads(l) for l in result.stdout.splitlines()]
        print("SELF_TEST "+json.dumps({"arm":name,"rows":rows,"passed":sum(r["passed"] for r in rows),"total":len(rows)}),flush=True)
        if name != "unmodified" and not all(r["passed"] for r in rows):
            raise RuntimeError("Candidate failed acceptance")
