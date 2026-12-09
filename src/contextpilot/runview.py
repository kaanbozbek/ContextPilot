"""Pure helpers behind the desktop UI: parse `ctxp run` output, read git
changes, describe project state and write a launcher. No Tk imports here,
so everything is unit-testable and reusable by the orchestrator."""
from __future__ import annotations

import ctypes
import html
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LOG = re.compile(r"^\[(ERROR|WARN |INFO | OK  )\]\s?(.*)$")
_REVIEW = re.compile(r"(?:^|\n)Specialist review \(([\w-]+)\):\n")
_TELEMETRY = '{\n  "run_id"'
_MAX_PREVIEW = 200_000


def no_window() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def log_level(line: str) -> str | None:
    """'error' / 'warn' / 'info' / 'ok' for ContextPilot log lines, else None."""
    match = _LOG.match(strip_ansi(line))
    if not match:
        return None
    return {"ERROR": "error", "WARN": "warn", "INFO": "info", "OK": "ok"}[match.group(1).strip()]


def _int(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def claude_total_tokens(event: dict) -> int | None:
    """All tokens processed in a Claude run, sub-agents included.

    `modelUsage` aggregates every model call of the session (sub-agents too);
    the top-level `usage` only covers the main agent, which under-counts runs
    that delegate. Falls back to `usage` when `modelUsage` is absent."""
    from .usage_budget import token_total
    models = event.get("modelUsage")
    if isinstance(models, dict) and models:
        totals = []
        for m in models.values():
            if not isinstance(m, dict):
                return None
            usage = {dst:m[src] for src,dst in (
                ("inputTokens","input_tokens"),("outputTokens","output_tokens"),
                ("cacheReadInputTokens","cache_read_input_tokens"),
                ("cacheCreationInputTokens","cache_creation_input_tokens")) if src in m}
            total = token_total("claude",usage)
            if total is None:
                return None
            totals.append(total)
        return sum(totals)
    usage = event.get("usage")
    return token_total("claude",usage) if isinstance(usage,dict) else None


def agent_message(raw: str) -> dict:
    """Extract the human-readable result from Claude (`--output-format json`)
    or Codex (`exec --json`) output. Unknown formats yield parsed=False."""
    out = {"parsed": False, "text": "", "denials": [], "is_error": False, "session_id": None,
           "total_tokens": None, "num_turns": None}
    for line in (raw or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("{") or '"result"' not in stripped:
            continue
        try:
            event = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            turns = event.get("num_turns")
            out.update(parsed=True, text=str(event.get("result") or "").strip(),
                       is_error=bool(event.get("is_error")),
                       session_id=event.get("session_id") if isinstance(event.get("session_id"), str) else None,
                       total_tokens=claude_total_tokens(event),
                       num_turns=turns if isinstance(turns, int) and not isinstance(turns, bool) else None)
            out["denials"] = [{"tool": d.get("tool_name", "?"), "input": d.get("tool_input") or {}}
                              for d in event.get("permission_denials") or [] if isinstance(d, dict)]
            return out
    texts, total, turns = [], 0, 0
    incomplete = False
    for line in (raw or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
            out["session_id"] = event["thread_id"]
        if event.get("type") in ("turn.failed", "error"):
            out["is_error"] = True
        if event.get("type") == "turn.completed":
            from .usage_budget import token_total
            usage = event.get("usage")
            count = token_total("codex", usage) if isinstance(usage, dict) else None
            if count is None:
                incomplete = True
            else:
                total += count
            turns += 1
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") in ("agent_message", "assistant_message") and item.get("text"):
            texts.append(str(item["text"]).strip())
    if turns:
        out.update(total_tokens=None if incomplete else total, num_turns=turns)
    if texts:
        out.update(parsed=True, text="\n\n".join(texts))
    return out


def parse_run_output(text: str) -> dict:
    """Split the combined stdout/stderr of `ctxp run` into its parts."""
    text = strip_ansi(text or "")
    info = {"errors": [], "warnings": [], "agent_text": "", "denials": [], "total_tokens": None, "num_turns": None,
            "agent_parsed": False, "telemetry": None, "review_role": None, "review_text": "", "body": ""}
    head = text
    start = text.rfind(_TELEMETRY)
    if start != -1:
        try:
            telemetry, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(telemetry, dict):
                info["telemetry"] = telemetry
                head = text[:start]
        except ValueError:
            pass
    review = _REVIEW.search(head)
    if review:
        info["review_role"] = review.group(1)
        raw_review = head[review.end():]
        head = head[:review.start()]
        parsed = agent_message(raw_review)
        info["review_text"] = parsed["text"] if parsed["parsed"] else raw_review.strip()
    body = []
    for line in head.splitlines():
        level = log_level(line)
        message = _LOG.match(line).group(2) if level else ""
        if level == "error":
            info["errors"].append(message)
        elif level == "warn":
            info["warnings"].append(message)
        elif level is None:
            body.append(line)
    info["body"] = "\n".join(body).strip()
    message = agent_message(info["body"])
    if message["parsed"]:
        info.update(agent_parsed=True, agent_text=message["text"], denials=message["denials"],
                    total_tokens=message["total_tokens"], num_turns=message["num_turns"])
    # The runner emits final telemetry for the complete multi-call run.
    record = info["telemetry"] or {}
    for key in ("total_tokens", "num_turns"):
        if key in record:
            info[key] = record[key]
    return info


# --- markdown ---------------------------------------------------------------

_INLINE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`)")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$")


def inline_parts(text: str) -> list[tuple[str, str]]:
    """[(kind, text)] with kind in text / strong / code."""
    parts = []
    for part in _INLINE.split(text or ""):
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            parts.append(("strong", part[2:-2]))
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            parts.append(("code", part[1:-1]))
        elif part:
            parts.append(("text", part))
    return parts


def _cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in line.split("|")]


def markdown_blocks(text: str) -> list[tuple]:
    """Small Markdown block parser shared by the Tk view and the HTML report.
    Blocks: ("h", level, text) ("li", depth, marker, text) ("p", text)
    ("code", text) ("table", header, rows) ("hr",)."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    blocks: list[tuple] = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if stripped.startswith("```"):
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i].rstrip())
                i += 1
            blocks.append(("code", "\n".join(body)))
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < len(lines) and _TABLE_RULE.match(lines[i + 1].strip()):
            header = _cells(stripped)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            blocks.append(("table", header, rows))
            continue
        if not stripped:
            i += 1
            continue
        if stripped in ("---", "***", "___"):
            blocks.append(("hr",))
        elif stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            blocks.append(("h", min(level, 4), stripped.lstrip("#").strip()))
        elif stripped[:2] in ("- ", "* ", "+ "):
            blocks.append(("li", (len(line) - len(line.lstrip())) // 2, "•", stripped[2:]))
        elif re.match(r"^\d+[.)] ", stripped):
            number, rest = re.split(r"[.)] ", stripped, maxsplit=1)
            blocks.append(("li", (len(line) - len(line.lstrip())) // 2, f"{number}.", rest))
        else:
            paragraph = [stripped]
            while i + 1 < len(lines):
                nxt = lines[i + 1].strip()
                if not nxt or nxt.startswith(("#", "|", "```", "- ", "* ", "+ ")) or re.match(r"^\d+[.)] ", nxt) \
                        or nxt in ("---", "***", "___"):
                    break
                paragraph.append(nxt)
                i += 1
            blocks.append(("p", " ".join(paragraph)))
        i += 1
    return blocks


def _html_inline(text: str) -> str:
    out = []
    for kind, part in inline_parts(text):
        escaped = html.escape(part)
        out.append(f"<strong>{escaped}</strong>" if kind == "strong" else
                   f"<code>{escaped}</code>" if kind == "code" else escaped)
    return "".join(out)


def markdown_to_html(text: str) -> str:
    out, open_list = [], False
    for block in markdown_blocks(text):
        if block[0] != "li" and open_list:
            out.append("</ul>")
            open_list = False
        kind = block[0]
        if kind == "h":
            out.append(f"<h{block[1] + 1}>{_html_inline(block[2])}</h{block[1] + 1}>")
        elif kind == "li":
            if not open_list:
                out.append("<ul>")
                open_list = True
            marker = "" if block[2] == "•" else f'<span class="num">{html.escape(block[2])}</span> '
            out.append(f'<li style="margin-left:{block[1] * 18}px">{marker}{_html_inline(block[3])}</li>')
        elif kind == "p":
            out.append(f"<p>{_html_inline(block[1])}</p>")
        elif kind == "code":
            out.append(f"<pre><code>{html.escape(block[1])}</code></pre>")
        elif kind == "hr":
            out.append("<hr>")
        elif kind == "table":
            head = "".join(f"<th>{_html_inline(c)}</th>" for c in block[1])
            body = "".join("<tr>" + "".join(f"<td>{_html_inline(c)}</td>" for c in row) + "</tr>" for row in block[2])
            out.append(f'<div class="table"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')
    if open_list:
        out.append("</ul>")
    return "\n".join(out)


_REPORT_CSS = """
:root{--bg:#f6f7fb;--card:#fff;--text:#172033;--muted:#5b6b8c;--border:#e2e6ef;--accent:#0f9f8f;--code:#eef2f8}
@media (prefers-color-scheme:dark){:root{--bg:#0f172a;--card:#16213a;--text:#e2e8f0;--muted:#8ea0c0;
--border:#2a3a5c;--accent:#2dd4bf;--code:#0f1a30}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.6 "Segoe UI",system-ui,-apple-system,sans-serif}
main{max-width:920px;margin:0 auto;padding:32px 20px 64px}
header h1{font-size:24px;line-height:1.3;margin:0 0 6px}.meta{color:var(--muted);font-size:13px;margin-bottom:20px}
.pills{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:24px}.pill{background:var(--card);border:1px solid var(--border);
border-radius:999px;padding:4px 12px;font-size:13px}.pill b{color:var(--accent);font-weight:600}
section{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:20px 24px;margin-bottom:18px}
section>h2:first-child{margin-top:0}h2{font-size:18px;color:var(--accent);margin:26px 0 8px}
h3{font-size:16px;margin:22px 0 6px}h4,h5{font-size:15px;margin:18px 0 4px}p{margin:8px 0}
ul{padding-left:20px;margin:6px 0}li{margin:3px 0}.num{color:var(--accent);font-weight:600}
code{font:13px/1.4 "Cascadia Mono",Consolas,monospace;background:var(--code);padding:1px 5px;border-radius:4px}
pre{background:var(--code);padding:12px 14px;border-radius:8px;overflow:auto}pre code{padding:0;background:none}
hr{border:0;border-top:1px solid var(--border);margin:18px 0}.table{overflow-x:auto;margin:10px 0}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;vertical-align:top;
padding:8px 10px;border-bottom:1px solid var(--border)}th{color:var(--muted);font-weight:600;font-size:13px}
.warn{color:#d97706}
"""


def report_html(record: dict, review_text: str = "") -> str:
    title = html.escape(record.get("task") or "Agent run")
    usage = record.get("usage") or {}
    try:
        when = datetime.fromisoformat(str(record.get("timestamp")).replace("Z", "+00:00")).astimezone() \
            .strftime("%d %b %Y, %H:%M")
    except ValueError:
        when = str(record.get("timestamp") or "")
    pills = [("Agent", record.get("agent", "?")), ("Duration", f"{record.get('duration_seconds', '—')}s"),
             ("Files changed", record.get("changed_files_count", "—")),
             ("Total tokens", record.get("total_tokens") or "—")]
    if isinstance(record.get("num_turns"), int):
        pills.append(("Turns", record["num_turns"]))
    parts = [f"<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" "
             f"content=\"width=device-width,initial-scale=1\"><title>{title}</title><style>{_REPORT_CSS}</style>"
             f"</head><body><main><header><h1>{title}</h1><div class=\"meta\">ContextPilot run · "
             f"{html.escape(when)}</div></header><div class=\"pills\">"]
    parts += [f'<span class="pill">{html.escape(k)}: <b>{html.escape(str(v))}</b></span>' for k, v in pills]
    parts.append("</div>")
    budget = record.get("token_budget") or {}
    if budget.get("limit") is not None:
        detail = f"{budget.get('known_tokens', 0):,} / {budget['limit']:,} reported tokens; {budget.get('status', '?')}"
        if not budget.get("complete"):
            detail += "; incomplete usage"
        parts.append("<section><h2>Token budget</h2><p>" + html.escape(detail) + "</p></section>")
    parts.append("<section><h2>Agent report</h2>" + (markdown_to_html(record.get("summary") or "")
                                                     or "<p>No report.</p>") + "</section>")
    if record.get("permission_denials"):
        parts.append('<section><h2>Blocked by permissions</h2><p class="warn">'
                     + html.escape(", ".join(record["permission_denials"])) + "</p></section>")
    if record.get("changed_files"):
        parts.append("<section><h2>Changed files</h2><ul>" + "".join(
            f"<li><code>{html.escape(p)}</code></li>" for p in record["changed_files"]) + "</ul></section>")
    review = review_text or (record.get("review") or {}).get("text") or ""
    if review:
        parts.append("<section><h2>Specialist review</h2>" + markdown_to_html(review) + "</section>")
    if record.get("checks"):
        rows = "".join(f"<tr><td><code>{html.escape(str(c.get('command')))}</code></td>"
                       f"<td>{html.escape(str(c.get('status')))}</td></tr>" for c in record["checks"])
        parts.append(f"<section><h2>Checks</h2><table><tbody>{rows}</tbody></table></section>")
    parts.append("</main></body></html>")
    return "".join(parts)


def write_report(record: dict, review_text: str = "") -> Path:
    folder = Path.home() / ".contextpilot" / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_-]", "", str(record.get("run_id") or "")) or datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"{name}.html"
    path.write_text(report_html(record, review_text), encoding="utf-8")
    return path


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=root,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                          encoding="utf-8", errors="replace", **no_window())


def _counted(path: str) -> bool:
    return bool(path) and not path.startswith(".ai-context/")


def git_changes(root: Path) -> list[dict]:
    """Uncommitted changes vs HEAD (the same set `ctxp run` reports),
    excluding generated .ai-context files."""
    try:
        if _git(root, "rev-parse", "--verify", "HEAD").returncode:
            return []
        statuses = {}
        for line in _git(root, "diff", "--name-status", "HEAD").stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                statuses[parts[-1]] = parts[0][:1]
        changes = []
        for line in _git(root, "diff", "--numstat", "HEAD").stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3 or not _counted(parts[-1]):
                continue
            added, removed, path = parts[0], parts[1], parts[-1]
            changes.append({"status": statuses.get(path, "M"), "path": path,
                            "added": added if added != "-" else "bin", "removed": removed if removed != "-" else "bin"})
        for path in _git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines():
            if not _counted(path):
                continue
            lines = "?"
            try:
                full = root / path
                if full.is_file() and full.stat().st_size <= _MAX_PREVIEW:
                    lines = str(len(full.read_text(encoding="utf-8", errors="replace").splitlines()))
            except OSError:
                pass
            changes.append({"status": "A", "path": path, "added": lines, "removed": "0", "untracked": True})
        return sorted(changes, key=lambda c: c["path"])
    except OSError:
        return []


def file_diff(root: Path, change: dict) -> str:
    if change.get("untracked"):
        full = root / change["path"]
        try:
            if full.stat().st_size > _MAX_PREVIEW:
                return f"new file {change['path']} (too large to preview)"
            content = full.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"new file {change['path']} (unreadable: {exc})"
        return f"new file {change['path']}\n@@ +1,{len(content.splitlines())} @@\n" + \
            "\n".join("+" + line for line in content.splitlines())
    try:
        diff = _git(root, "diff", "HEAD", "--", change["path"]).stdout
    except OSError as exc:
        return f"git diff failed: {exc}"
    return diff[:_MAX_PREVIEW] or "(no textual diff)"


def project_state(root: Path) -> dict:
    state = {"initialized": (root / ".ai-context").is_dir(), "git": "none", "changed": 0, "runs": 0}
    try:
        if _git(root, "rev-parse", "--is-inside-work-tree").returncode:
            return state
        if _git(root, "rev-parse", "--verify", "HEAD").returncode:
            state["git"] = "no-commits"
            return state
        state["changed"] = len(git_changes(root))
        state["git"] = "dirty" if state["changed"] else "clean"
        branch = _git(root, "branch", "--show-current").stdout.strip()
        state["branch"] = branch or "detached"
    except OSError:
        return state
    usage = root / ".ai-context" / "agent-usage.jsonl"
    if usage.is_file():
        try:
            state["runs"] = sum(1 for line in usage.open(encoding="utf-8", errors="replace") if line.strip())
        except OSError:
            pass
    return state


def find_claude_session(root: Path, timestamp: str) -> str | None:
    """For runs recorded before session ids were stored: find the headless
    Claude session ContextPilot started in `root` that ended at `timestamp`."""
    try:
        ended = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None
    folder = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    best = None
    try:
        files = list(folder.glob("*.jsonl"))
    except OSError:
        return None
    for path in files:
        try:
            gap = abs(path.stat().st_mtime - ended)
            if gap > 300 or (best and gap >= best[0]):
                continue
            with path.open(encoding="utf-8", errors="replace") as stream:
                head = "".join(next(stream, "") for _ in range(12))
        except OSError:
            continue
        if "The fresh ContextPilot bundle" in head or "The ContextPilot bundle below" in head:
            best = (gap, path.stem)
    return best[1] if best else None


# --- launcher -------------------------------------------------------------

def gui_python() -> Path:
    exe = Path(sys.executable)
    if os.name == "nt":
        windowed = exe.with_name("pythonw.exe")
        if windowed.exists():
            return windowed
    return exe


def launcher_script(python: Path) -> str:
    if os.name == "nt":
        return ("@echo off\r\n"
                "rem ContextPilot desktop launcher, generated by `ctxp ui --create-launcher`.\r\n"
                "rem Re-run that command if you reinstall Python or ContextPilot.\r\n"
                f'start "" "{python}" -m contextpilot.desktop\r\n')
    return ("#!/bin/sh\n"
            "# ContextPilot desktop launcher, generated by `ctxp ui --create-launcher`.\n"
            f'exec "{python}" -m contextpilot.desktop "$@"\n')


def desktop_dir() -> Path:
    if os.name == "nt":
        try:
            buffer = ctypes.create_unicode_buffer(260)
            # CSIDL_DESKTOPDIRECTORY = 0x10; follows OneDrive/folder redirection.
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buffer) == 0 and buffer.value:
                return Path(buffer.value)
        except (AttributeError, OSError):
            pass
    return Path.home() / "Desktop"


def create_launcher(destination: Path | None = None) -> Path:
    folder = Path(destination) if destination else desktop_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = "ContextPilot.bat" if os.name == "nt" else "contextpilot-ui.sh"
    path = folder / name
    path.write_text(launcher_script(gui_python()), encoding="utf-8", newline="")
    if os.name != "nt":
        path.chmod(0o755)
    return path
