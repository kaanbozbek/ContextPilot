"""Local, explicitly approved feedback. Never learns rules from raw agent output."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from pathlib import Path
from .intent import technical_terms

def read_records(path: Path, limit: int = 200) -> list[dict]:
    from collections import deque
    if not path.is_file() or path.is_symlink():
        return []
    records = deque(maxlen=limit)
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if len(line) > 100000:
                continue
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    records.append(value)
            except ValueError:
                continue
    return list(records)

def approve_feedback(root: Path, run_id: str, note: str, accepted: bool) -> None:
    if not isinstance(accepted, bool):
        raise ValueError("A positive or negative outcome is required.")
    note = " ".join(note.split())
    if not note or len(note) > 500:
        raise ValueError("Enter a reviewed note of 1–500 characters.")
    folder = root / ".ai-context"
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Initialize the selected project first.")
    records = read_records(folder / "agent-usage.jsonl")
    if not run_id or not any(r.get("run_id") == run_id for r in records):
        raise ValueError("Select a recorded agent run.")
    path = folder / "approved-feedback.jsonl"
    if path.is_symlink():
        raise ValueError("Feedback path must not be a symlink.")
    entry = {"run_id": run_id, "accepted": accepted, "note": note,
             "approved_at": datetime.now(timezone.utc).isoformat()}
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

def relevant_feedback(root: Path, task: str, limit: int = 3) -> list[str]:
    terms = set(technical_terms(task))
    records = read_records(root / ".ai-context" / "approved-feedback.jsonl")
    latest = {r.get("run_id"): r for r in records}
    scored = []
    for r in latest.values():
        note = r.get("note")
        if not isinstance(note, str) or not note or len(note) > 500:
            continue
        score = len(terms.intersection(technical_terms(note)))
        if score:
            scored.append((score, r.get("approved_at", ""), note))
    scored.sort(reverse=True)
    return [item[2] for item in scored[:limit]]

def summarize_usage(root: Path) -> dict:
    records = read_records(root / ".ai-context" / "agent-usage.jsonl")
    feedback = read_records(root / ".ai-context" / "approved-feedback.jsonl")
    latest = {r.get("run_id"): r for r in feedback if r.get("run_id")}
    return {"runs": records[-50:], "run_count": len(records),
            "feedback_count": len(latest),
            "accepted_count": sum(r.get("accepted") is True for r in latest.values()),
            "rejected_count": sum(r.get("accepted") is False for r in latest.values())}
