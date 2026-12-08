"""`ctxp dashboard` — a local, read-only web view over one or more
projects' `.ai-context/`, with a live-updating Graphify graph. Zero extra
dependencies: stdlib http.server for the backend, vanilla JS + CDN
libraries (marked.js for markdown, d3.js for the graph) on the frontend.

Runs as a detached background process by default (PID/log files under
`~/.contextpilot/`) so `ctxp dashboard` returns control to the shell
immediately; pass `--foreground` for the old blocking behavior, and
`--stop` to kill the background instance. A single running instance can
show multiple projects — every project `ctxp dashboard` (or `ctxp init`)
has touched is registered in `~/.contextpilot/projects.json` and appears
in the sidebar's project switcher, no restart needed to see a new one.
"""
from __future__ import annotations

import http.server
import json
import os
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from importlib import resources
from pathlib import Path

from .common import load_project_config, log_error, log_info, log_ok, log_step, log_warn
from .watcher import WatchEngine

_DOC_FILES = [
    "00_PROJECT_OVERVIEW.md",
    "01_ARCHITECTURE.md",
    "02_MODULE_MAP.md",
    "03_API_MAP.md",
    "04_INFRA_MAP.md",
    "07_INTEGRATIONS.md",
    "08_RUNTIME_MAP.md",
    "modules/frontend.md",
    "modules/backend.md",
    "modules/infra.md",
    "modules/ai-analysis.md",
    "current-task.md",
    "todo-task.md",
    "symbol-map.md",
    "test-impact.md",
    "drift-report.md",
    "secrets-report.md",
    "current-bundle.md",
    "command-policy.md",
    "COMMANDS_GUIDE.md",
    "AGENT_INTEGRATIONS.md",
    "MCP_USAGE.md",
]

_CONFIG_DIR = Path.home() / ".contextpilot"
_REGISTRY_PATH = _CONFIG_DIR / "projects.json"
_PID_PATH = _CONFIG_DIR / "dashboard.pid"
_LOG_PATH = _CONFIG_DIR / "dashboard.log"


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------------
# Project registry: every project ctxp has touched, so one dashboard can
# switch between them without restarting.
# ---------------------------------------------------------------------------

def load_registry() -> list[dict]:
    data = _read_json(_REGISTRY_PATH)
    return data if isinstance(data, list) else []


def save_registry(entries: list[dict]) -> None:
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _REGISTRY_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def register_project(root: Path) -> None:
    entries = load_registry()
    root_str = str(root)
    now = datetime.now().isoformat(timespec="seconds")
    for e in entries:
        if e.get("path") == root_str:
            e["last_seen"] = now
            e["name"] = root.name
            save_registry(entries)
            return
    entries.append({"path": root_str, "name": root.name, "last_seen": now})
    save_registry(entries)


def list_known_projects() -> list[dict]:
    """Registered projects that still exist on disk (silently drops ones
    that were deleted/moved since last registration)."""
    entries = load_registry()
    kept = []
    for e in entries:
        p = Path(e.get("path", ""))
        if p.is_dir():
            e["has_context"] = (p / ".ai-context").is_dir()
            kept.append(e)
    if len(kept) != len(entries):
        save_registry(kept)
    return sorted(kept, key=lambda e: e.get("last_seen", ""), reverse=True)


def build_state(root: Path, engine: WatchEngine) -> dict:
    ai_dir = root / ".ai-context"
    docs = {}
    for name in _DOC_FILES:
        content = _read_text(ai_dir / name)
        if content is not None:
            docs[name] = content

    graph = _read_json(root / "graphify-out" / "graph.json")

    bundles_dir = ai_dir / "bundles"
    bundles = sorted(p.name for p in bundles_dir.glob("*.md")) if bundles_dir.is_dir() else []

    from .learning import summarize_usage
    return {
        "agent_observability": summarize_usage(root),
        "version": engine.last_fingerprint,
        "project_root": str(root),
        "project_name": root.name,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "meta": _read_json(ai_dir / ".bootstrap-meta.json"),
        "docs": docs,
        "latest_impact": _read_text(ai_dir / "latest-impact.md"),
        "graph": graph,
        "watch": {
            "interval": engine.interval,
            "with_graphify": engine.with_graphify,
            "with_repomix": engine.with_repomix,
        },
        "index_available": (ai_dir / "index.sqlite").is_file(),
        "symbols_available": (ai_dir / "symbol-map.md").is_file(),
        "bundles": bundles,
    }


class ProjectEngines:
    """Holds one WatchEngine per project root, created (and started) lazily
    on first request — so switching to a project you haven't viewed yet in
    this dashboard session "just works" without a restart."""

    def __init__(self, interval: float, with_graphify: bool, with_repomix: bool):
        self._engines: dict[str, WatchEngine] = {}
        self._lock = threading.Lock()
        self.interval = interval
        self.with_graphify = with_graphify
        self.with_repomix = with_repomix

    def get(self, root: Path) -> WatchEngine:
        key = str(root)
        with self._lock:
            engine = self._engines.get(key)
            if engine is None:
                engine = WatchEngine(root, interval=self.interval,
                                      with_graphify=self.with_graphify, with_repomix=self.with_repomix)
                engine.start_background()
                self._engines[key] = engine
                register_project(root)
            return engine

    def stop_all(self) -> None:
        for engine in self._engines.values():
            engine.stop()


def _make_handler(engines: ProjectEngines, default_root: Path):
    index_html = resources.files("contextpilot").joinpath("dashboard_assets", "index.html").read_text(encoding="utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # silence default stderr access logs
            return

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _query(self) -> dict:
            return urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

        def _project_root(self) -> Path:
            proj = self._query().get("project", [None])[0]
            return Path(proj) if proj else default_root

        def do_GET(self) -> None:  # noqa: N802 (stdlib method name)
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", index_html.encode("utf-8"))
            elif path == "/api/projects":
                body = {"projects": list_known_projects(), "default": str(default_root)}
                self._send(200, "application/json", json.dumps(body).encode("utf-8"))
            elif path == "/api/state":
                root = self._project_root()
                if not (root / ".ai-context").is_dir():
                    self._send(404, "application/json",
                                json.dumps({"error": f"No .ai-context/ at {root}"}).encode("utf-8"))
                    return
                engine = engines.get(root)
                state = build_state(root, engine)
                self._send(200, "application/json", json.dumps(state).encode("utf-8"))
            elif path == "/api/tokens":
                root = self._project_root()
                from .tokens import compute_token_report
                report = compute_token_report(root)
                self._send(200, "application/json", json.dumps(report).encode("utf-8"))
            else:
                self._send(404, "text/plain", b"not found")

    return Handler


class DashboardServer:
    def __init__(self, root: Path, host: str = "127.0.0.1", port: int = 8765,
                 interval: float = 2.0, with_graphify: bool = False, with_repomix: bool = False):
        self.root = root
        self.host = host
        self.port = port
        self.engines = ProjectEngines(interval=interval, with_graphify=with_graphify, with_repomix=with_repomix)
        self.engines.get(root)  # start + register the launching project immediately
        handler = _make_handler(self.engines, root)
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.httpd = socketserver.ThreadingTCPServer((host, port), handler)

    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def serve_forever(self, open_browser: bool = True) -> None:
        log_step("ContextPilot Dashboard running")
        log_info(f"URL:     {self.url()}")
        log_info(f"Project: {self.root}")
        log_info("Ctrl+C to stop.")
        if open_browser:
            threading.Timer(0.4, lambda: webbrowser.open(self.url())).start()
        try:
            self.httpd.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            print()
            log_info("Shutting down...")
            self.engines.stop_all()
            self.httpd.shutdown()
            self.httpd.server_close()
            log_ok("Stopped.")


# ---------------------------------------------------------------------------
# Background process management
# ---------------------------------------------------------------------------

def _is_process_alive(pid: int) -> bool:
    if os.name == 'nt':
        # os.kill(pid, 0) is destructive on Windows; background mode is disabled there.
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _read_pid() -> int | None:
    text = _read_text(_PID_PATH)
    if not text:
        return None
    try:
        return int(text.strip())
    except ValueError:
        return None


def _wait_for_port(host: str, port: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def stop_background_dashboard() -> int:
    pid = _read_pid()
    if pid is None or not _is_process_alive(pid):
        log_info("No running background dashboard found.")
        _PID_PATH.unlink(missing_ok=True)
        return 0
    os.kill(pid, signal.SIGTERM)
    _PID_PATH.unlink(missing_ok=True)
    log_ok(f"Stopped background dashboard (pid {pid}).")
    return 0


def run_dashboard(root: Path, host: str, port: int, interval: float,
                   with_graphify: bool, with_repomix: bool, no_browser: bool,
                   foreground: bool = False, stop: bool = False) -> int:
    load_project_config(root)

    if os.name == 'nt':
        if stop:
            log_warn('Windows dashboard runs in foreground; stop it with Ctrl+C.')
            return 0
        foreground = True
    if stop:
        return stop_background_dashboard()

    if not foreground:
        existing_pid = _read_pid()
        if existing_pid and _is_process_alive(existing_pid):
            register_project(root)
            log_ok(f"Dashboard already running (pid {existing_pid}) at http://{host}:{port}/")
            log_info(f"Registered '{root.name}' in the project switcher.")
            if not no_browser:
                webbrowser.open(f"http://{host}:{port}/?project={root}")
            return 0

        _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        log_step("Starting ContextPilot Dashboard in the background")
        cmd = [sys.executable, "-m", "contextpilot.cli", "dashboard", str(root),
               "--host", host, "--port", str(port), "--interval", str(interval), "--foreground"]
        if with_graphify:
            cmd.append("--with-graphify")
        if with_repomix:
            cmd.append("--with-repomix")
        if no_browser:
            cmd.append("--no-browser")
        try:
            with open(_LOG_PATH, "ab") as logf:
                proc = subprocess.Popen(cmd, stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            log_error(f"Could not start background dashboard process: {exc}")
            return 1
        _PID_PATH.write_text(str(proc.pid), encoding="utf-8")

        if _wait_for_port(host, port):
            log_ok(f"Dashboard running in the background (pid {proc.pid}).")
            log_info(f"URL:  http://{host}:{port}/")
            log_info(f"Log:  {_LOG_PATH}")
            log_info("Stop with: ctxp dashboard --stop")
        else:
            log_warn(f"Started (pid {proc.pid}) but couldn't confirm it's listening yet — check {_LOG_PATH}.")
        return 0

    # --foreground: blocking, same as before this change.
    server = DashboardServer(root, host=host, port=port, interval=interval,
                              with_graphify=with_graphify, with_repomix=with_repomix)
    try:
        server.serve_forever(open_browser=not no_browser)
    except OSError as exc:
        log_warn(f"Could not start dashboard server on {host}:{port}: {exc}")
        return 1
    return 0
