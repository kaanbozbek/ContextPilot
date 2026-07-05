"""Shared file-change watching engine.

One engine, three consumers:
  - `ctxp watch`        runs it in the foreground in a terminal
  - `ctxp dashboard`    runs it in a background thread for live updates
  - `ctxp install-service` runs `ctxp watch` itself via systemd/launchd

Uses simple mtime/size fingerprinting rather than a native filesystem-events
library (inotify/FSEvents), so there's no extra dependency and it behaves
identically on Linux, macOS, and WSL.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .common import OPTS, _SKIP_DIR_NAMES, load_project_config, log_info, log_ok, update_latest_impact
from .graphify import run_graphify_codeonly
from .repomix import run_repomix

# Directories never worth fingerprinting: ignored dirs (node_modules, .git,
# ...), .ai-context itself, and Graphify's output — all three would cause a
# refresh loop to see itself as "another change" if included.
_ALWAYS_SKIP = {".ai-context"}


def _should_skip_dir(name: str) -> bool:
    return name in _SKIP_DIR_NAMES or name in _ALWAYS_SKIP or name.startswith("graphify-out")


def compute_fingerprint(root: Path) -> str:
    """Cheap hash of (relative path, mtime_ns, size) for every non-ignored
    file under root. Changes whenever a tracked file is added, removed, or
    modified — without needing to read file contents."""
    h = hashlib.sha256()
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _should_skip_dir(d))
        rel_dir = Path(dirpath).relative_to(root)
        for fn in sorted(filenames):
            fp = Path(dirpath) / fn
            try:
                st = fp.stat()
            except OSError:
                continue
            h.update(str(rel_dir / fn).encode("utf-8", "ignore"))
            h.update(str(st.st_mtime_ns).encode())
            h.update(str(st.st_size).encode())
    return h.hexdigest()


@dataclass
class WatchEvent:
    fingerprint: str
    changed: bool
    ran_graphify: bool = False
    ran_repomix: bool = False


class WatchEngine:
    """Polls a project directory for changes and reacts to them. Drive it
    manually with poll_once(), or continuously with run_loop() / start_background()."""

    def __init__(
        self,
        root: Path,
        interval: float = 2.0,
        with_graphify: bool = False,
        with_repomix: bool = False,
        on_change: Optional[Callable[["WatchEvent"], None]] = None,
    ) -> None:
        self.root = Path(root)
        self.interval = interval
        self.with_graphify = with_graphify
        self.with_repomix = with_repomix
        self.on_change = on_change
        self._last_fingerprint: Optional[str] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    @property
    def last_fingerprint(self) -> Optional[str]:
        with self._lock:
            return self._last_fingerprint

    def poll_once(self, force: bool = False) -> WatchEvent:
        """Compute the current fingerprint; if it differs from the last
        known one (or force=True), refresh latest-impact.md and optionally
        re-run Graphify/Repomix. Returns what happened either way."""
        fp = compute_fingerprint(self.root)
        with self._lock:
            changed = force or fp != self._last_fingerprint
            self._last_fingerprint = fp

        event = WatchEvent(fingerprint=fp, changed=changed)
        if changed:
            update_latest_impact(self.root)
            if self.with_graphify:
                run_graphify_codeonly(self.root)
                event.ran_graphify = True
            if self.with_repomix:
                run_repomix(self.root)
                event.ran_repomix = True
            if self.on_change:
                self.on_change(event)
        return event

    def run_loop(self) -> None:
        log_info(f"Watching {self.root} (interval={self.interval}s, Ctrl+C to stop)")
        self.poll_once(force=True)  # prime; don't treat the first scan as a "change"
        while not self._stop.is_set():
            if self._stop.wait(self.interval):
                break
            event = self.poll_once()
            if event.changed:
                log_ok(f"Change detected — latest-impact.md updated ({time.strftime('%H:%M:%S')})")

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self.run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=max(5.0, self.interval + 1))


def run_watch(root: Path, interval: float, with_graphify: bool, with_repomix: bool, once: bool) -> int:
    load_project_config(root)
    engine = WatchEngine(root, interval=interval, with_graphify=with_graphify, with_repomix=with_repomix)
    if once:
        event = engine.poll_once(force=True)
        log_ok(f"Single check complete (fingerprint {event.fingerprint[:12]}...).")
        return 0
    try:
        engine.run_loop()
    except KeyboardInterrupt:
        print()
        log_info("Stopped.")
    return 0
