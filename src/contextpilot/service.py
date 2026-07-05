"""`ctxp install-service` — installs `ctxp watch` as a
background service so context stays fresh without a terminal open.

- Linux / WSL (with a systemd user session): a systemd --user unit
- macOS: a launchd LaunchAgent

Everything here is generated (unit file / plist) even if the final
enable/load step can't complete in the current environment (e.g. a
container, or WSL without systemd enabled) — the file is still written so
it can be installed manually, and the failure is reported clearly instead
of crashing.
"""
from __future__ import annotations

import hashlib
import platform
import plistlib
import re
import shutil
import subprocess
from pathlib import Path

from .common import log_error, log_info, log_ok, log_step, log_warn


def _slug_for(root: Path) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", root.name).strip("-") or "project"
    digest = hashlib.sha1(str(root.resolve()).encode("utf-8")).hexdigest()[:8]
    return f"{name}-{digest}"


def _contextpilot_executable() -> str:
    exe = shutil.which("ctxp")
    if exe:
        return exe
    # Fall back to `python -m contextpilot.cli`, which works even if the
    # console-script shim isn't on PATH in whatever context installs this.
    import sys
    return f"{sys.executable} -m contextpilot.cli"


def _watch_args(interval: float, with_graphify: bool, with_repomix: bool) -> list[str]:
    args = ["watch", "--interval", str(interval)]
    if with_graphify:
        args.append("--with-graphify")
    if with_repomix:
        args.append("--with-repomix")
    return args


# ---------------------------------------------------------------------------
# systemd (Linux / WSL)
# ---------------------------------------------------------------------------

def _systemd_unit_path(slug: str) -> Path:
    return Path.home() / ".config" / "systemd" / "user" / f"ctxp-watch-{slug}.service"


def _install_systemd(root: Path, interval: float, with_graphify: bool, with_repomix: bool) -> int:
    slug = _slug_for(root)
    unit_path = _systemd_unit_path(slug)
    unit_path.parent.mkdir(parents=True, exist_ok=True)

    exe = _contextpilot_executable()
    args = " ".join(_watch_args(interval, with_graphify, with_repomix))

    unit_content = f"""[Unit]
Description=ctxp watch for {root}

[Service]
Type=simple
WorkingDirectory={root}
ExecStart={exe} {args}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""
    unit_path.write_text(unit_content, encoding="utf-8")
    log_ok(f"Wrote unit file: {unit_path}")

    unit_name = unit_path.name
    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, capture_output=True, text=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", unit_name], check=True, capture_output=True, text=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        log_warn(f"Unit file was written, but enabling it failed: {detail}")
        log_warn("This is normal in containers, or on WSL without a systemd user session enabled.")
        log_warn(f"On a real Linux desktop / WSL with systemd, run manually: systemctl --user enable --now {unit_name}")
        return 1

    log_ok(f"Service enabled and started: {unit_name}")
    log_info(f"Logs: journalctl --user -u {unit_name} -f")
    log_info(f"Stop/remove later: ctxp install-service --uninstall {root}")
    return 0


def _uninstall_systemd(root: Path) -> int:
    slug = _slug_for(root)
    unit_path = _systemd_unit_path(slug)
    unit_name = unit_path.name
    if unit_path.is_file():
        subprocess.run(["systemctl", "--user", "disable", "--now", unit_name], capture_output=True, text=True)
        unit_path.unlink()
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
        log_ok(f"Removed service: {unit_name}")
        return 0
    log_warn(f"No service found for {root} ({unit_path}).")
    return 1


# ---------------------------------------------------------------------------
# launchd (macOS)
# ---------------------------------------------------------------------------

def _launchd_plist_path(slug: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"com.ai-context.watch.{slug}.plist"


def _install_launchd(root: Path, interval: float, with_graphify: bool, with_repomix: bool) -> int:
    slug = _slug_for(root)
    plist_path = _launchd_plist_path(slug)
    plist_path.parent.mkdir(parents=True, exist_ok=True)

    exe = _contextpilot_executable()
    program_args = exe.split(" ") + _watch_args(interval, with_graphify, with_repomix)
    log_dir = Path.home() / "Library" / "Logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    label = f"com.ai-context.watch.{slug}"
    plist_data = {
        "Label": label,
        "ProgramArguments": program_args,
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(log_dir / f"ctxp-watch-{slug}.log"),
        "StandardErrorPath": str(log_dir / f"ctxp-watch-{slug}.err.log"),
    }
    with plist_path.open("wb") as f:
        plistlib.dump(plist_data, f)
    log_ok(f"Wrote launch agent: {plist_path}")

    try:
        subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=True, capture_output=True, text=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        log_warn(f"Plist was written, but loading it failed: {detail}")
        log_warn(f"Load manually: launchctl load -w {plist_path}")
        return 1

    log_ok(f"Service loaded and started: {label}")
    log_info(f"Logs: {log_dir / f'ctxp-watch-{slug}.log'}")
    log_info(f"Stop/remove later: ctxp install-service --uninstall {root}")
    return 0


def _uninstall_launchd(root: Path) -> int:
    slug = _slug_for(root)
    plist_path = _launchd_plist_path(slug)
    if plist_path.is_file():
        subprocess.run(["launchctl", "unload", "-w", str(plist_path)], capture_output=True, text=True)
        plist_path.unlink()
        log_ok(f"Removed launch agent for {root}.")
        return 0
    log_warn(f"No launch agent found for {root} ({plist_path}).")
    return 1


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_install_service(root: Path, interval: float, with_graphify: bool, with_repomix: bool, uninstall: bool) -> int:
    system = platform.system()
    log_step("Install background service" if not uninstall else "Uninstall background service")

    if system == "Linux":
        if not shutil.which("systemctl"):
            log_error("systemctl not found. This needs systemd (native Linux, or WSL with systemd enabled in /etc/wsl.conf).")
            return 1
        return _uninstall_systemd(root) if uninstall else _install_systemd(root, interval, with_graphify, with_repomix)

    if system == "Darwin":
        return _uninstall_launchd(root) if uninstall else _install_launchd(root, interval, with_graphify, with_repomix)

    log_warn(f"No native background-service support for {system}.")
    log_warn("On Windows, use Task Scheduler to run `ctxp watch` at logon, or run it in a terminal you keep open.")
    return 1
