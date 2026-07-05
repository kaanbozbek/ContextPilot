"""Secret Redaction Scanner: `ctxp secrets-check` — flags likely
secrets in `.ai-context/*` and changed files. Never prints the actual
value, only a redacted preview and the suspected type."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .common import OPTS, ensure_dir, get_git_changed_files, get_git_staged_files, log_info, safe_read_text

# (label, pattern). Patterns are deliberately broad recall over precision —
# false positives here just mean "double-check," false negatives mean a
# leaked credential shipped in generated docs.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("AWS Access Key ID", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("AWS Secret Access Key", re.compile(r"aws_secret_access_key\s*[:=]\s*\S+", re.IGNORECASE)),
    ("RSA private key", re.compile(r"-----BEGIN RSA PRIVATE KEY-----")),
    ("OpenSSH private key", re.compile(r"-----BEGIN OPENSSH PRIVATE KEY-----")),
    ("Generic private key", re.compile(r"-----BEGIN PRIVATE KEY-----")),
    ("OpenAI API key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}")),
    ("Slack bot token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}")),
    ("JWT-looking token", re.compile(r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")),
    ("URL with embedded credentials", re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://[^/\s:]+:[^/\s@]+@")),
    ("Env-style secret assignment", re.compile(
        r"\b([A-Z][A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PRIVATE_KEY)[A-Z0-9_]*)\s*[:=]\s*['\"]?[^\s'\"]{6,}",
    )),
]

_SKIP_IF_PLACEHOLDER = re.compile(r"^(your[_-]?|<|\$\{|xxx|todo|changeme|example|redacted)", re.IGNORECASE)


@dataclass
class SecretFinding:
    path: str
    line: int
    kind: str
    preview: str


def _redact(line: str) -> str:
    line = line.strip()
    if len(line) > 60:
        line = line[:40] + "…"
    # redact anything after the first = or : that looks like a value
    line = re.sub(r"([:=]\s*)(\S{3,})", lambda m: m.group(1) + m.group(2)[:2] + "***REDACTED***", line, count=1)
    return line


def scan_text_for_secrets(path: str, text: str) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for i, line in enumerate(text.splitlines(), start=1):
        if _SKIP_IF_PLACEHOLDER.search(line.strip()):
            continue
        for label, pattern in _PATTERNS:
            if pattern.search(line):
                findings.append(SecretFinding(path=path, line=i, kind=label, preview=_redact(line)))
                break  # one finding per line is enough signal
    return findings


def scan_for_secrets(root: Path) -> list[SecretFinding]:
    findings: list[SecretFinding] = []

    ai_dir = root / ".ai-context"
    if ai_dir.is_dir():
        for p in ai_dir.rglob("*"):
            if not p.is_file() or p.suffix.lower() in (".json", ".sqlite", ".sqlite3"):
                continue
            text = safe_read_text(p)
            if text:
                findings.extend(scan_text_for_secrets(str(p.relative_to(root)), text))

    changed = list(dict.fromkeys(get_git_changed_files(root) + get_git_staged_files(root)))
    for rel in changed:
        fp = root / rel
        if not fp.is_file():
            continue
        text = safe_read_text(fp)
        if text:
            findings.extend(scan_text_for_secrets(rel, text))

    env_example = root / ".env.example"
    if env_example.is_file():
        text = safe_read_text(env_example)
        if text:
            findings.extend(scan_text_for_secrets(".env.example", text))

    return findings


def render_secrets_report(findings: list[SecretFinding]) -> str:
    status = "Warning" if findings else "OK"
    if findings:
        lines = [f"- `{f.path}:{f.line}` possible {f.kind.lower()}. Value redacted: `{f.preview}`" for f in findings[:60]]
        findings_block = "\n".join(lines)
        if len(findings) > 60:
            findings_block += f"\n- ...and {len(findings) - 60} more."
    else:
        findings_block = "(none found)"

    return f"""# Secrets Report

## Status
{status}

## Findings
{findings_block}

## Recommendation
Keep variable names only. Do not store actual secret values in context files.
"""


def run_secrets_check(root: Path, strict: bool) -> int:
    findings = scan_for_secrets(root)
    content = render_secrets_report(findings)

    ai_dir = root / ".ai-context"
    ensure_dir(ai_dir)
    if not OPTS.dry_run:
        (ai_dir / "secrets-report.md").write_text(content, encoding="utf-8")
        log_info("wrote: .ai-context/secrets-report.md")

    print(content)
    if findings and strict:
        return 1
    return 0
