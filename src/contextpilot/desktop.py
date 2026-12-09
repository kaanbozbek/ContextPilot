"""Native local project manager; no browser filesystem permissions or HTTP writes.

Pure-stdlib Tk UI: a sidebar (project, status, navigation, actions) and three
pages: New task, Result (summary / changes / review / checks / live log) and
History. Parsing and git helpers live in `runview` so they stay testable."""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from .common import detect_repo_root
from .learning import approve_feedback, summarize_usage
from .runview import (create_launcher, file_diff, find_claude_session, git_changes, inline_parts, log_level,
                      markdown_blocks, no_window, parse_run_output, project_state, strip_ansi, write_report)


def project_root(value: str) -> Path:
    if not value.strip():
        raise ValueError("Choose a project directory.")
    selected = Path(value).expanduser().resolve()
    if not selected.is_dir() or selected == Path.home().resolve() or selected == Path(selected.anchor):
        raise ValueError("Choose a project folder, not your home or drive root.")
    root = detect_repo_root(selected).resolve()
    if root != selected:
        raise ValueError(f"Choose the repository root: {root}")
    if not any((root / marker).exists() for marker in
               (".git", "package.json", "pyproject.toml", "requirements.txt", "go.mod",
                "Cargo.toml", "pom.xml", "*.sln", ".ai-context", "Dockerfile")) and not list(root.glob("*.sln")):
        raise ValueError("No project marker found. Choose an existing repository or project.")
    if (root / ".ai-context").is_symlink():
        raise ValueError("Generated context directory must not be a symlink.")
    return root


def cli_command(*args: str) -> list[str]:
    python = Path(sys.executable)
    if os.name == "nt" and python.name.lower() == "pythonw.exe":
        console = python.with_name("python.exe")
        if console.is_file():
            python = console
    return [str(python), "-m", "contextpilot.cli", *args]


def process_options() -> dict:
    return no_window()


INIT_STEPS = (("init", "--no-install", "--no-graphify", "--no-repomix"), ("integrations", "--apply"))


def initialize_project(root: Path) -> str:
    output = []
    for args in INIT_STEPS:
        result = subprocess.run(cli_command(*args), cwd=root, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", timeout=300, **process_options())
        output.append(result.stdout[-15000:])
        if result.returncode:
            raise RuntimeError("\n".join(output))
    from .dashboard import register_project
    register_project(root)
    return "\n".join(output)


_PREFS = Path.home() / ".contextpilot" / "desktop.json"


def _load_prefs() -> dict:
    try:
        value = json.loads(_PREFS.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_prefs(prefs: dict) -> None:
    try:
        _PREFS.parent.mkdir(parents=True, exist_ok=True)
        _PREFS.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
    except OSError:
        pass


def _local_time(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().strftime("%d %b %H:%M")
    except (ValueError, AttributeError):
        return stamp or "—"


def _num(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value/1000:.1f}k" if value >= 10000 else f"{value:,}"


def _turns(record: dict, parsed: dict | None = None) -> str:
    value = record.get("num_turns", (parsed or {}).get("num_turns"))
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "—"


def _duration(seconds) -> str:
    if not isinstance(seconds, (int, float)):
        return "—"
    seconds = int(seconds)
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _tokens(record: dict, parsed: dict | None = None) -> int | None:
    """Total tokens of the run including subagents (input, cache and output).
    Older records only have the main agent's `usage`."""
    for value in (record.get("total_tokens"), (parsed or {}).get("total_tokens")):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    usage = record.get("usage") or {}
    values = [usage.get(k) for k in ("input_tokens", "cache_creation_input_tokens",
                                     "cache_read_input_tokens", "output_tokens")]
    total = sum(v for v in values if isinstance(v, int))
    return total if any(isinstance(v, int) for v in values) else None


TABLE = "\x00table"  # chunk marker: (TABLE, (header, rows)) is drawn as a real table


def _inline_chunks(text: str, base: tuple) -> list[tuple[str, tuple]]:
    tags = {"strong": ("strong",), "code": ("code",), "text": ()}
    return [(part, base + tags[kind]) for kind, part in inline_parts(text)]


def markdown_chunks(text: str) -> list[tuple]:
    """Markdown → (text, tags) chunks for a Tk Text widget: headings, lists,
    paragraphs, fenced code, rules, tables, **bold** and `code`."""
    chunks: list[tuple] = []
    for block in markdown_blocks(text):
        kind = block[0]
        if kind == "h":
            chunks.append((block[2] + "\n", ("mdh",)))
        elif kind == "p":
            chunks += _inline_chunks(block[1], ("para",)) + [("\n", ("para",))]
        elif kind == "li":
            chunks.append(("    " * block[1] + block[2] + "  ", ("bullet", "accentfg")))
            chunks += _inline_chunks(block[3], ("bullet",)) + [("\n", ("bullet",))]
        elif kind == "code":
            chunks.append((block[1] + "\n", ("codeblock",)))
        elif kind == "hr":
            chunks.append(("\n", ("para",)))
        elif kind == "table":
            chunks.append((TABLE, (block[1], block[2])))
    return chunks


def _checks_summary(record: dict) -> tuple[str, str]:
    """(label, tone) for a telemetry record's checks."""
    checks = record.get("checks") or []
    if not record.get("checks_requested"):
        return "off", "muted"
    if not checks:
        return "none found", "warn"
    passed = sum(c.get("status") == "passed" for c in checks)
    return f"{passed}/{len(checks)} passed", "ok" if passed == len(checks) else "err"


# --- theme ----------------------------------------------------------------

P = {  # mirrors the web dashboard palette
    "bg": "#0f172a", "side": "#0b1222", "panel": "#131d33", "card": "#16213a", "card2": "#1c2b4a",
    "field": "#0f1a30", "border": "#2a3a5c", "hover": "#22325a", "text": "#e2e8f0", "muted": "#8ea0c0",
    "faint": "#5b6b8c", "accent": "#2dd4bf", "accent_hover": "#5eead4", "accent_press": "#14b8a6",
    "on_accent": "#042f2e", "accent_dim": "#134e4a", "ok": "#34d399", "warn": "#f59e0b", "err": "#f87171",
    "info": "#22d3ee", "add_bg": "#0f2f26", "del_bg": "#3a1620",
}


def main() -> int:
    try:
        import tkinter as tk
        import tkinter.font as tkfont
        from tkinter import ttk, filedialog, messagebox, simpledialog
    except ImportError:
        print("Tkinter unavailable. Install Python with Tcl/Tk support (standard Windows installer).", file=sys.stderr)
        return 1

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    try:
        app = tk.Tk()
    except tk.TclError as exc:
        print(f"Cannot open desktop UI: {exc}", file=sys.stderr)
        return 1

    scale = max(1.0, app.winfo_fpixels("1i") / 96)

    def px(value: float) -> int:
        return int(round(value * scale))

    families = set(tkfont.families(app))
    ui_family = next((f for f in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue", "Helvetica")
                      if f in families), "TkDefaultFont")
    mono_family = next((f for f in ("Cascadia Mono", "Cascadia Code", "Consolas", "Menlo", "DejaVu Sans Mono")
                        if f in families), "TkFixedFont")
    F = {
        "body": (ui_family, 10), "bold": (ui_family, 10, "bold"), "small": (ui_family, 9),
        "small_bold": (ui_family, 9, "bold"), "h1": (ui_family, 18, "bold"), "h2": (ui_family, 12, "bold"),
        "brand": (ui_family, 14, "bold"), "metric": (ui_family, 15, "bold"), "input": (ui_family, 11),
        "mono": (mono_family, 10), "section": (ui_family, 8, "bold"),
    }

    app.title("ContextPilot")
    screen_w, screen_h = app.winfo_screenwidth(), app.winfo_screenheight()
    width, height = min(px(1240), int(screen_w * 0.92)), min(px(820), int(screen_h * 0.86))
    app.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 3)}")
    app.minsize(min(px(980), width), min(px(620), height))
    app.configure(bg=P["bg"])
    if os.name == "nt":
        try:  # dark title bar on Windows 10 20H1+ / 11
            import ctypes
            app.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
            dark = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        except (AttributeError, OSError):
            pass

    style = ttk.Style(app)
    style.theme_use("clam")
    style.configure(".", background=P["bg"], foreground=P["text"], fieldbackground=P["field"],
                    bordercolor=P["border"], lightcolor=P["bg"], darkcolor=P["bg"], troughcolor=P["panel"],
                    focuscolor=P["accent"], selectbackground=P["accent_dim"], selectforeground=P["text"],
                    insertcolor=P["text"], font=F["body"])
    for name, bg in (("TFrame", P["bg"]), ("Side.TFrame", P["side"]), ("Card.TFrame", P["card"]),
                     ("SideCard.TFrame", P["panel"])):
        style.configure(name, background=bg)
    style.configure("Card.TFrame", bordercolor=P["border"], relief="solid", borderwidth=1)
    style.configure("SideCard.TFrame", bordercolor=P["border"], relief="solid", borderwidth=1)
    labels = {
        "TLabel": (P["bg"], P["text"], F["body"]), "Muted.TLabel": (P["bg"], P["muted"], F["body"]),
        "H1.TLabel": (P["bg"], P["text"], F["h1"]), "H2.TLabel": (P["bg"], P["text"], F["h2"]),
        "Side.TLabel": (P["side"], P["text"], F["body"]), "SideMuted.TLabel": (P["side"], P["muted"], F["small"]),
        "Brand.TLabel": (P["side"], P["text"], F["brand"]), "BrandDot.TLabel": (P["side"], P["accent"], F["brand"]),
        "Section.TLabel": (P["side"], P["faint"], F["section"]),
        "SC.TLabel": (P["panel"], P["text"], F["bold"]), "SCMuted.TLabel": (P["panel"], P["muted"], F["small"]),
        "Card.TLabel": (P["card"], P["text"], F["body"]), "CardMuted.TLabel": (P["card"], P["muted"], F["small"]),
        "Metric.TLabel": (P["card"], P["text"], F["metric"]),
    }
    for name, (bg, fg, font) in labels.items():
        style.configure(name, background=bg, foreground=fg, font=font)
    for tone in ("ok", "warn", "err", "info", "muted", "faint"):
        style.configure(f"SC{tone}.TLabel", background=P["panel"], foreground=P[tone], font=F["small"])
        style.configure(f"Metric{tone}.TLabel", background=P["card"], foreground=P[tone], font=F["metric"])
    badge_tones = {"idle": (P["card2"], P["muted"]), "run": ("#0b3b4a", P["info"]), "ok": ("#0d3b2e", P["ok"]),
                   "warn": ("#3d2c08", P["warn"]), "err": ("#41141c", P["err"])}
    for tone, (bg, fg) in badge_tones.items():
        style.configure(f"Badge{tone}.TLabel", background=bg, foreground=fg, font=F["small_bold"],
                        padding=(px(10), px(3)))

    button_pad = (px(14), px(7))
    style.configure("TButton", background=P["card2"], foreground=P["text"], bordercolor=P["border"],
                    lightcolor=P["card2"], darkcolor=P["card2"], padding=button_pad, relief="flat",
                    focusthickness=0, focuscolor=P["card2"], font=F["body"])
    style.map("TButton", background=[("disabled", P["panel"]), ("pressed", P["border"]), ("active", P["hover"])],
              foreground=[("disabled", P["faint"])], lightcolor=[("active", P["hover"])],
              darkcolor=[("active", P["hover"])])
    style.configure("Accent.TButton", background=P["accent"], foreground=P["on_accent"], bordercolor=P["accent"],
                    lightcolor=P["accent"], darkcolor=P["accent"], focuscolor=P["accent"], font=F["bold"])
    style.map("Accent.TButton",
              background=[("disabled", P["border"]), ("pressed", P["accent_press"]), ("active", P["accent_hover"])],
              lightcolor=[("active", P["accent_hover"])], darkcolor=[("active", P["accent_hover"])],
              foreground=[("disabled", P["faint"])], bordercolor=[("disabled", P["border"])])
    style.configure("Danger.TButton", background="#4a1820", foreground=P["err"], bordercolor="#6b2430",
                    lightcolor="#4a1820", darkcolor="#4a1820")
    style.map("Danger.TButton", background=[("active", "#5c1e28")])
    for name, bg, fg in (("Nav.TButton", P["side"], P["muted"]), ("NavActive.TButton", P["card2"], P["text"]),
                         ("Side.TButton", P["side"], P["text"])):
        style.configure(name, background=bg, foreground=fg, bordercolor=bg, lightcolor=bg, darkcolor=bg,
                        focuscolor=bg, anchor="w", padding=(px(12), px(7)), font=F["bold"] if name == "NavActive.TButton" else F["body"])
        style.map(name, background=[("disabled", P["side"]), ("active", P["panel"])],
                  lightcolor=[("active", P["panel"])], darkcolor=[("active", P["panel"])],
                  bordercolor=[("active", P["panel"])], foreground=[("disabled", P["faint"]), ("active", P["text"])])

    style.configure("TNotebook", background=P["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure("TNotebook.Tab", background=P["bg"], foreground=P["muted"], padding=(px(14), px(7)),
                    borderwidth=0, lightcolor=P["bg"], darkcolor=P["bg"], bordercolor=P["bg"], font=F["bold"])
    style.map("TNotebook.Tab", background=[("selected", P["card"]), ("active", P["panel"])],
              foreground=[("selected", P["accent"]), ("active", P["text"])],
              lightcolor=[("selected", P["card"])], bordercolor=[("selected", P["border"])])

    style.configure("Treeview", background=P["card"], fieldbackground=P["card"], foreground=P["text"],
                    bordercolor=P["border"], lightcolor=P["card"], darkcolor=P["card"],
                    rowheight=px(30), font=F["body"])
    style.configure("Treeview.Heading", background=P["panel"], foreground=P["muted"], relief="flat",
                    bordercolor=P["border"], lightcolor=P["panel"], darkcolor=P["panel"],
                    font=F["small_bold"], padding=(px(8), px(6)))
    style.map("Treeview", background=[("selected", P["accent_dim"])], foreground=[("selected", P["text"])])
    style.map("Treeview.Heading", background=[("active", P["card2"])])

    style.configure("TCombobox", fieldbackground=P["field"], background=P["card2"], foreground=P["text"],
                    arrowcolor=P["muted"], bordercolor=P["border"], lightcolor=P["field"], darkcolor=P["field"],
                    padding=(px(8), px(6)), insertcolor=P["text"])
    style.map("TCombobox", fieldbackground=[("readonly", P["field"]), ("focus", P["field"])],
              bordercolor=[("focus", P["accent"])], selectbackground=[("!focus", P["field"])],
              selectforeground=[("!focus", P["text"])])
    app.option_add("*TCombobox*Listbox.background", P["card"])
    app.option_add("*TCombobox*Listbox.foreground", P["text"])
    app.option_add("*TCombobox*Listbox.selectBackground", P["accent_dim"])
    app.option_add("*TCombobox*Listbox.selectForeground", P["text"])
    app.option_add("*TCombobox*Listbox.font", F["body"])
    app.option_add("*TCombobox*Listbox.borderWidth", 0)

    style.configure("TCheckbutton", background=P["bg"], foreground=P["text"], indicatorbackground=P["field"],
                    indicatorforeground=P["on_accent"], indicatormargin=(0, 0, px(8), 0), font=F["body"],
                    indicatorsize=px(14), focuscolor=P["bg"],
                    upperbordercolor=P["border"], lowerbordercolor=P["border"])
    style.map("TCheckbutton", indicatorbackground=[("selected", P["accent"]), ("active", P["card2"])],
              background=[("active", P["bg"])])
    style.configure("Seg.Toolbutton", background=P["field"], foreground=P["muted"], bordercolor=P["border"],
                    lightcolor=P["field"], darkcolor=P["field"], padding=(px(16), px(6)), font=F["bold"],
                    anchor="center")
    style.map("Seg.Toolbutton", background=[("selected", P["accent_dim"]), ("active", P["panel"])],
              foreground=[("selected", P["accent"]), ("active", P["text"])],
              bordercolor=[("selected", P["accent_press"])])
    for orient in ("Vertical", "Horizontal"):
        style.configure(f"{orient}.TScrollbar", background=P["border"], troughcolor=P["card"],
                        bordercolor=P["card"], arrowcolor=P["muted"], lightcolor=P["border"],
                        darkcolor=P["border"], gripcount=0, arrowsize=px(12))
        style.map(f"{orient}.TScrollbar", background=[("active", P["faint"])])
    style.configure("Horizontal.TProgressbar", background=P["accent"], troughcolor=P["panel"],
                    bordercolor=P["side"], lightcolor=P["accent"], darkcolor=P["accent"], thickness=px(4))
    style.configure("TPanedwindow", background=P["bg"])
    style.configure("Sash", sashthickness=px(6), background=P["bg"], gripcount=0)

    def text_box(parent, mono=False, height=None, wrap="word", editable=False):
        frame = ttk.Frame(parent, style="Card.TFrame")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        widget = tk.Text(frame, wrap=wrap, font=F["mono"] if mono else F["body"], bg=P["card"], fg=P["text"],
                         insertbackground=P["text"], relief="flat", bd=0, highlightthickness=0,
                         padx=px(14), pady=px(12), selectbackground=P["accent_dim"], selectforeground=P["text"],
                         spacing1=px(1), spacing3=px(2), undo=editable)
        if height:
            widget.configure(height=height)
        widget.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        bar.grid(row=0, column=1, sticky="ns")
        widget.configure(yscrollcommand=bar.set)
        if wrap == "none":
            hbar = ttk.Scrollbar(frame, orient="horizontal", command=widget.xview)
            hbar.grid(row=1, column=0, sticky="ew")
            widget.configure(xscrollcommand=hbar.set)
        widget.tag_configure("h1", font=(ui_family, 13, "bold"), spacing1=px(4), spacing3=px(6))
        widget.tag_configure("h2", font=F["bold"], foreground=P["accent"], spacing1=px(12), spacing3=px(4))
        widget.tag_configure("muted", foreground=P["muted"])
        widget.tag_configure("faint", foreground=P["faint"])
        widget.tag_configure("mono", font=F["mono"])
        for tone in ("ok", "warn", "err", "info"):
            widget.tag_configure(tone, foreground=P[tone])
        widget.tag_configure("add", foreground="#86efac", background=P["add_bg"])
        widget.tag_configure("del", foreground="#fca5a5", background=P["del_bg"])
        widget.tag_configure("hunk", foreground=P["info"])
        widget.tag_configure("meta", foreground=P["muted"], font=(mono_family, 10, "bold"))
        widget.tag_configure("bullet", lmargin1=px(8), lmargin2=px(26))
        widget.tag_configure("mdh", font=(ui_family, 11, "bold"), foreground=P["text"], spacing1=px(10), spacing3=px(3))
        widget.tag_configure("strong", font=F["bold"])
        widget.tag_configure("code", font=F["mono"], foreground="#a5f3fc", background=P["field"])
        widget.tag_configure("codeblock", font=F["mono"], background=P["field"], lmargin1=px(10), lmargin2=px(10))
        widget.tag_configure("accentfg", foreground=P["accent"])
        widget.tag_configure("para", spacing3=px(8))
        if not editable:
            widget.configure(state="disabled")
        return frame, widget

    def scroll_with(widget, child):
        child.bind("<MouseWheel>", lambda e: widget.yview_scroll(int(-e.delta / 120), "units"))

    def make_table(widget, header, rows):
        """A real grid table embedded in a Text widget."""
        columns = max([len(header)] + [len(r) for r in rows])
        available = max(px(520), widget.winfo_width() - px(70))
        wrap = max(px(120), available // max(1, columns) - px(24))
        table = tk.Frame(widget, bg=P["border"], bd=0)
        for r, row in enumerate([header] + rows):
            for c in range(columns):
                cell = row[c] if c < len(row) else ""
                parts = inline_parts(cell)
                is_code = bool(parts) and all(kind == "code" for kind, _ in parts)
                plain = "".join(part for _, part in inline_parts(cell))
                label = tk.Label(table, text=plain, justify="left", anchor="nw", wraplength=wrap,
                                 bg=P["card2"] if r == 0 else P["card"],
                                 fg=P["muted"] if r == 0 else ("#a5f3fc" if is_code else P["text"]),
                                 font=F["small_bold"] if r == 0 else (F["mono"] if is_code else F["body"]),
                                 padx=px(10), pady=px(6))
                label.grid(row=r, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))
                scroll_with(widget, label)
        for c in range(columns):
            table.columnconfigure(c, weight=1, minsize=wrap // 2)
        return table

    def write(widget, chunks, clear=True):
        """chunks: iterable of (text, tags); (TABLE, (header, rows)) embeds a table."""
        widget.configure(state="normal")
        if clear:
            for child in getattr(widget, "_embedded", []):
                child.destroy()
            widget._embedded = []
            widget.delete("1.0", "end")
        for text, tags in chunks:
            if text == TABLE:
                table = make_table(widget, *tags)
                widget._embedded.append(table)
                widget.window_create("end", window=table, padx=px(2), pady=px(6))
                widget.insert("end", "\n", ("para",))
            else:
                widget.insert("end", text, tags)
        widget.configure(state="disabled")

    def tree(parent, columns, height=None):
        frame = ttk.Frame(parent, style="Card.TFrame")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        view = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", selectmode="browse",
                            height=height or 10)
        for key, title, width, anchor in columns:
            view.heading(key, text=title, anchor=anchor)
            view.column(key, width=px(width), anchor=anchor, stretch=key in ("path", "task", "command"))
        view.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(frame, orient="vertical", command=view.yview)
        bar.grid(row=0, column=1, sticky="ns")
        view.configure(yscrollcommand=bar.set)
        for tone in ("ok", "warn", "err", "muted"):
            view.tag_configure(tone, foreground=P[tone])
        return frame, view

    # --- state -------------------------------------------------------------
    prefs = _load_prefs()
    selected = tk.StringVar()
    status = tk.StringVar(value="Choose a project to get started.")
    agent = tk.StringVar(value=prefs.get("agent") if prefs.get("agent") in ("codex", "claude") else "claude")
    check = tk.BooleanVar(value=bool(prefs.get("check", True)))
    review = tk.BooleanVar(value=bool(prefs.get("review", False)))
    repair = tk.BooleanVar(value=False)  # opt in again for every new desktop session
    token_budget = tk.StringVar(value="")
    context_mode = tk.StringVar(value="auto")
    events: queue.Queue = queue.Queue()
    state = {"busy": False, "proc": None, "started": 0.0, "changes": [], "page": "task", "stopped": False,
             "current": None, "review": ""}
    dashboard_processes: list[subprocess.Popen] = []
    buttons: list = []

    app.columnconfigure(1, weight=1)
    app.rowconfigure(0, weight=1)

    # --- sidebar -----------------------------------------------------------
    side = ttk.Frame(app, style="Side.TFrame", padding=(px(18), px(20), px(18), px(16)), width=px(290))
    side.grid(row=0, column=0, sticky="ns")
    side.grid_propagate(False)
    side.columnconfigure(0, weight=1)
    brand = ttk.Frame(side, style="Side.TFrame")
    brand.grid(row=0, column=0, sticky="w")
    ttk.Label(brand, text="●", style="BrandDot.TLabel").pack(side="left", padx=(0, px(6)))
    ttk.Label(brand, text="ContextPilot", style="Brand.TLabel").pack(side="left")
    ttk.Label(side, text="Local workspace for coding agents", style="SideMuted.TLabel",
              wraplength=px(250)).grid(row=1, column=0, sticky="w", pady=(px(2), px(18)))

    ttk.Label(side, text="PROJECT", style="Section.TLabel").grid(row=2, column=0, sticky="w", pady=(0, px(6)))
    project_box = ttk.Combobox(side, textvariable=selected)
    project_box.grid(row=3, column=0, sticky="ew")
    browse_row = ttk.Frame(side, style="Side.TFrame")
    browse_row.grid(row=4, column=0, sticky="ew", pady=(px(6), px(10)))
    browse_row.columnconfigure(0, weight=1)

    card = ttk.Frame(side, style="SideCard.TFrame", padding=(px(12), px(10)))
    card.grid(row=5, column=0, sticky="ew")
    card.columnconfigure(1, weight=1)
    card_name = ttk.Label(card, text="No project selected", style="SC.TLabel")
    card_name.grid(row=0, column=0, columnspan=2, sticky="w")
    card_path = ttk.Label(card, text="", style="SCMuted.TLabel", wraplength=px(230))
    card_path.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, px(6)))
    card_rows = {}
    for i, key in enumerate(("context", "git", "runs")):
        dot = ttk.Label(card, text="●", style="SCfaint.TLabel")
        dot.grid(row=2 + i, column=0, sticky="w", padx=(0, px(6)))
        label = ttk.Label(card, text="—", style="SCMuted.TLabel")
        label.grid(row=2 + i, column=1, sticky="w")
        card_rows[key] = (dot, label)

    ttk.Label(side, text="WORKSPACE", style="Section.TLabel").grid(row=6, column=0, sticky="w", pady=(px(20), px(6)))
    nav = ttk.Frame(side, style="Side.TFrame")
    nav.grid(row=7, column=0, sticky="ew")
    nav.columnconfigure(0, weight=1)
    ttk.Label(side, text="ACTIONS", style="Section.TLabel").grid(row=8, column=0, sticky="w", pady=(px(20), px(6)))
    side_actions = ttk.Frame(side, style="Side.TFrame")
    side_actions.grid(row=9, column=0, sticky="ew")
    side_actions.columnconfigure(0, weight=1)
    side.rowconfigure(10, weight=1)
    footer = ttk.Frame(side, style="Side.TFrame")
    footer.grid(row=11, column=0, sticky="ew")
    footer.columnconfigure(0, weight=1)
    progress = ttk.Progressbar(footer, mode="indeterminate", style="Horizontal.TProgressbar")
    progress.grid(row=0, column=0, sticky="ew", pady=(0, px(8)))
    progress.grid_remove()
    ttk.Label(footer, textvariable=status, style="SideMuted.TLabel", wraplength=px(250)).grid(row=1, column=0, sticky="w")

    # --- pages -------------------------------------------------------------
    main_area = ttk.Frame(app, padding=(px(28), px(22), px(28), px(20)))
    main_area.grid(row=0, column=1, sticky="nsew")
    main_area.columnconfigure(0, weight=1)
    main_area.rowconfigure(0, weight=1)
    pages = {}
    for key in ("task", "result", "history"):
        page = ttk.Frame(main_area)
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(0, weight=1)
        pages[key] = page

    nav_buttons = {}

    def show(page_key):
        state["page"] = page_key
        pages[page_key].tkraise()
        for key, button in nav_buttons.items():
            button.configure(style="NavActive.TButton" if key == page_key else "Nav.TButton")
        if page_key == "history":
            refresh_history()

    for i, (key, label) in enumerate((("task", "New task"), ("result", "Result"), ("history", "History"))):
        button = ttk.Button(nav, text=label, style="Nav.TButton", command=lambda k=key: show(k))
        button.grid(row=i, column=0, sticky="ew", pady=px(1))
        nav_buttons[key] = button

    # Task page
    task_page = pages["task"]
    task_page.rowconfigure(2, weight=1)
    ttk.Label(task_page, text="New task", style="H1.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(task_page, text="Describe what the agent should do. Turkish or English both work.",
              style="Muted.TLabel").grid(row=1, column=0, sticky="nw", pady=(px(2), px(14)))
    task_frame, task_input = text_box(task_page, height=6, editable=True)
    task_input.configure(font=F["input"], insertwidth=px(2))
    task_frame.grid(row=2, column=0, sticky="nsew")
    placeholder = "e.g. Rename the app to SRE Ledger everywhere and design a simple SVG logo for it."

    def show_placeholder(_=None):
        if not task_input.get("1.0", "end").strip():
            task_input.delete("1.0", "end")
            task_input.insert("1.0", placeholder, ("faint",))

    def hide_placeholder(_=None):
        if task_input.get("1.0", "end").strip() == placeholder:
            task_input.delete("1.0", "end")

    def task_text() -> str:
        value = task_input.get("1.0", "end").strip()
        return "" if value == placeholder else value

    task_input.bind("<FocusIn>", hide_placeholder)
    task_input.bind("<FocusOut>", show_placeholder)
    show_placeholder()

    options = ttk.Frame(task_page)
    options.grid(row=3, column=0, sticky="ew", pady=(px(16), 0))
    ttk.Label(options, text="Agent", style="Muted.TLabel").pack(side="left", padx=(0, px(10)))
    for name in ("claude", "codex"):
        ttk.Radiobutton(options, text=name.capitalize(), value=name, variable=agent,
                        style="Seg.Toolbutton").pack(side="left")
    ttk.Checkbutton(options, text="Run project checks", variable=check).pack(side="left", padx=(px(24), 0))
    ttk.Checkbutton(options, text="Specialist review (read-only, extra tokens)",
                    variable=review).pack(side="left", padx=(px(18), 0))

    task_buttons = ttk.Frame(task_page)
    task_buttons.grid(row=4, column=0, sticky="ew", pady=(px(18), 0))
    ttk.Checkbutton(task_buttons, text="Auto-repair (up to 2 retries, extra tokens)",
                    variable=repair).pack(side="right", padx=(px(8), 0))
    budget_row = ttk.Frame(task_page)
    budget_row.grid(row=6, column=0, sticky="ew", pady=(px(10), 0))
    ttk.Label(budget_row, text="Per-run token budget (optional, between calls)").pack(side="left")
    ttk.Entry(budget_row, textvariable=token_budget, width=12).pack(side="left", padx=(px(8), 0))
    ttk.Label(budget_row, text="Context").pack(side="left", padx=(px(12), 0))
    ttk.Combobox(budget_row, textvariable=context_mode, values=("auto", "bypass", "light", "deep", "classic"),
                 state="readonly", width=10).pack(side="left", padx=(px(4), 0))
    ttk.Label(task_page, text=("Prepare context only builds the bundle — nothing changes. Run agent lets the "
                               "agent edit project files; ContextPilot never commits or pushes. Review every "
                               "change under Result → Changes.   Ctrl+Enter runs the agent."),
              style="Muted.TLabel", wraplength=px(820), justify="left").grid(row=5, column=0, sticky="w",
                                                                                pady=(px(14), 0))

    # Result page
    result_page = pages["result"]
    result_page.rowconfigure(3, weight=1)
    header = ttk.Frame(result_page)
    header.grid(row=0, column=0, sticky="ew")
    header.columnconfigure(0, weight=1)
    result_title = ttk.Label(header, text="No run yet", style="H1.TLabel")
    result_title.grid(row=0, column=0, sticky="w")
    result_badge = ttk.Label(header, text="IDLE", style="Badgeidle.TLabel")
    result_badge.grid(row=0, column=1, sticky="e", padx=(px(12), 0))
    html_button = ttk.Button(header, text="Open as HTML")
    html_button.grid(row=0, column=2, sticky="e", padx=(px(10), 0))
    html_button.grid_remove()
    stop_button = ttk.Button(header, text="■  Stop", style="Danger.TButton")
    stop_button.grid(row=0, column=3, sticky="e", padx=(px(10), 0))
    stop_button.grid_remove()
    result_sub = ttk.Label(result_page, text="Prepare context or run an agent from New task.", style="Muted.TLabel",
                           wraplength=px(860), justify="left")
    result_sub.grid(row=1, column=0, sticky="w", pady=(px(2), px(14)))

    metrics = ttk.Frame(result_page)
    metrics.grid(row=2, column=0, sticky="ew", pady=(0, px(14)))
    metric_labels = {}
    for i, (key, title) in enumerate((("time", "Duration"), ("files", "Files changed"), ("tokens", "Total tokens"),
                                      ("turns", "Turns"), ("checks", "Checks"))):
        metrics.columnconfigure(i, weight=1, uniform="metric")
        box = ttk.Frame(metrics, style="Card.TFrame", padding=(px(14), px(10)))
        box.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else px(10), 0))
        ttk.Label(box, text=title.upper(), style="CardMuted.TLabel").pack(anchor="w")
        value = ttk.Label(box, text="—", style="Metric.TLabel")
        value.pack(anchor="w", pady=(px(2), 0))
        metric_labels[key] = value

    def set_metric(key, text, tone=None):
        metric_labels[key].configure(text=text, style=f"Metric{tone}.TLabel" if tone else "Metric.TLabel")

    result_tabs = ttk.Notebook(result_page)
    result_tabs.grid(row=3, column=0, sticky="nsew")
    summary_frame, summary_text = text_box(result_tabs)
    changes_tab = ttk.Frame(result_tabs, padding=(0, px(8), 0, 0))
    review_frame, review_text = text_box(result_tabs)
    checks_tab = ttk.Frame(result_tabs, padding=(0, px(8), 0, 0))
    log_frame, log_text = text_box(result_tabs, mono=True)
    for frame, title in ((summary_frame, "Summary"), (changes_tab, "Changes"), (review_frame, "Review"),
                         (checks_tab, "Checks"), (log_frame, "Live log")):
        result_tabs.add(frame, text=title)

    reply_bar = ttk.Frame(result_page, style="Card.TFrame", padding=(px(14), px(10)))
    reply_bar.grid(row=4, column=0, sticky="ew", pady=(px(12), 0))
    reply_bar.columnconfigure(0, weight=1)
    reply_hint = ttk.Label(reply_bar, text="Reply to the agent — it continues the same session with your answer.",
                           style="CardMuted.TLabel")
    reply_hint.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, px(6)))
    reply_input = tk.Text(reply_bar, height=2, wrap="word", font=F["input"], bg=P["field"], fg=P["text"],
                          insertbackground=P["text"], relief="flat", bd=0, highlightthickness=1,
                          highlightbackground=P["border"], highlightcolor=P["accent"], padx=px(10), pady=px(8),
                          selectbackground=P["accent_dim"], undo=True)
    reply_input.grid(row=1, column=0, sticky="ew")
    reply_button = ttk.Button(reply_bar, text="Send reply  ↵", style="Accent.TButton")
    reply_button.grid(row=1, column=1, sticky="ns", padx=(px(10), 0))
    reply_bar.grid_remove()

    changes_tab.columnconfigure(0, weight=1)
    changes_tab.rowconfigure(1, weight=1)
    changes_bar = ttk.Frame(changes_tab)
    changes_bar.grid(row=0, column=0, sticky="ew", pady=(0, px(8)))
    changes_info = ttk.Label(changes_bar, text="Uncommitted changes vs HEAD (generated .ai-context files excluded).",
                             style="Muted.TLabel")
    changes_info.pack(side="left")
    split = ttk.Panedwindow(changes_tab, orient="horizontal")
    split.grid(row=1, column=0, sticky="nsew")
    files_frame, files_view = tree(split, (("st", "", 34, "center"), ("path", "File", 260, "w"),
                                           ("add", "+", 52, "e"), ("del", "−", 52, "e")))
    diff_frame, diff_text = text_box(split, mono=True, wrap="none")
    split.add(files_frame, weight=1)
    split.add(diff_frame, weight=3)

    checks_tab.columnconfigure(0, weight=1)
    checks_tab.rowconfigure(1, weight=1)
    checks_note = ttk.Label(checks_tab, text="", style="Muted.TLabel", wraplength=px(860), justify="left")
    checks_note.grid(row=0, column=0, sticky="w", pady=(0, px(8)))
    checks_frame, checks_view = tree(checks_tab, (("command", "Command", 520, "w"), ("status", "Status", 110, "w"),
                                                  ("exit", "Exit code", 90, "e")))
    checks_frame.grid(row=1, column=0, sticky="nsew")

    # History page
    history_page = pages["history"]
    history_page.rowconfigure(2, weight=1)
    history_head = ttk.Frame(history_page)
    history_head.grid(row=0, column=0, sticky="ew")
    history_head.columnconfigure(0, weight=1)
    ttk.Label(history_head, text="Run history", style="H1.TLabel").grid(row=0, column=0, sticky="w")
    history_summary = ttk.Label(history_page, text="", style="Muted.TLabel")
    history_summary.grid(row=1, column=0, sticky="w", pady=(px(2), px(14)))
    history_split = ttk.Panedwindow(history_page, orient="vertical")
    history_split.grid(row=2, column=0, sticky="nsew")
    runs_frame, runs_view = tree(history_split, (
        ("time", "When", 110, "w"), ("task", "Task", 300, "w"), ("agent", "Agent", 70, "w"),
        ("dur", "Duration", 80, "e"), ("files", "Files", 55, "e"), ("tokens", "Tokens", 80, "e"),
        ("turns", "Turns", 55, "e"), ("checks", "Checks", 105, "w"), ("review", "Review", 90, "w")))
    detail_frame, detail_text = text_box(history_split)
    history_split.add(runs_frame, weight=3)
    history_split.add(detail_frame, weight=2)
    history_buttons = ttk.Frame(history_page)
    history_buttons.grid(row=3, column=0, sticky="ew", pady=(px(12), 0))
    history_runs: dict[str, dict] = {}

    # --- helpers -----------------------------------------------------------
    def root_or_error():
        try:
            return project_root(selected.get())
        except (ValueError, OSError) as exc:
            messagebox.showerror("Project", str(exc), parent=app)
            return None

    def quiet_root():
        try:
            return project_root(selected.get())
        except (ValueError, OSError):
            return None

    def refresh_projects():
        from .dashboard import list_known_projects
        try:
            project_box["values"] = [r["path"] for r in list_known_projects()]
        except (OSError, ValueError, KeyError):
            project_box["values"] = []

    def set_card_row(key, text, tone):
        dot, label = card_rows[key]
        dot.configure(style=f"SC{tone}.TLabel")
        label.configure(text=text)

    def refresh_card():
        root = quiet_root()
        if root is None:
            card_name.configure(text="No project selected" if not selected.get().strip() else "Not a project root")
            card_path.configure(text=selected.get().strip())
            for key in card_rows:
                set_card_row(key, "—", "faint")
            return
        info = project_state(root)
        if not state["busy"] and status.get().startswith("Choose a project"):
            status.set("Ready.")
        card_name.configure(text=root.name)
        card_path.configure(text=str(root))
        set_card_row("context", "Context initialized" if info["initialized"] else "Not initialized",
                     "ok" if info["initialized"] else "warn")
        git_text = {"none": ("Not a git repository", "err"), "no-commits": ("Git: no commits yet", "warn"),
                    "clean": (f"Git: {info.get('branch', '')} · clean", "ok"),
                    "dirty": (f"Git: {info.get('branch', '')} · {info['changed']} uncommitted", "warn")}[info["git"]]
        set_card_row("git", *git_text)
        set_card_row("runs", f"{info['runs']} recorded run(s)", "info" if info["runs"] else "faint")

    def project_changed(_=None):
        if quiet_root() is not None:
            prefs["project"] = str(quiet_root())
            _save_prefs(prefs)
        refresh_card()
        if state["page"] == "history":
            refresh_history()
        if not state["busy"]:
            refresh_changes()

    def browse():
        value = filedialog.askdirectory(parent=app, title="Select project root", mustexist=True)
        if value:
            selected.set(value)
            project_changed()

    ttk.Button(browse_row, text="Browse…", style="TButton", command=browse).grid(row=0, column=0, sticky="ew")

    def set_badge(text, tone):
        result_badge.configure(text=text.upper(), style=f"Badge{tone}.TLabel")

    def tick():
        if state["busy"]:
            elapsed = time.monotonic() - state["started"]
            set_metric("time", _duration(elapsed), "info")
            app.after(1000, tick)

    def set_busy(value, label=""):
        state["busy"] = value
        for button in buttons:
            button.configure(state="disabled" if value else "normal")
        if value:
            status.set(label)
            progress.grid()
            progress.start(12)
        else:
            progress.stop()
            progress.grid_remove()
            stop_button.grid_remove()

    # --- changes view ------------------------------------------------------
    def refresh_changes():
        root = quiet_root()
        files_view.delete(*files_view.get_children())
        state["changes"] = git_changes(root) if root else []
        for i, change in enumerate(state["changes"]):
            tone = {"A": "ok", "D": "err"}.get(change["status"], "warn")
            files_view.insert("", "end", iid=str(i), tags=(tone,),
                              values=(change["status"], change["path"], change["added"], change["removed"]))
        count = len(state["changes"])
        result_tabs.tab(changes_tab, text=f"Changes ({count})" if count else "Changes")
        if count:
            files_view.selection_set("0")
        else:
            write(diff_text, [("No uncommitted changes.", ("muted",))])
        return count

    def show_diff(_=None):
        root = quiet_root()
        chosen = files_view.selection()
        if not root or not chosen:
            return
        diff = file_diff(root, state["changes"][int(chosen[0])])
        chunks = []
        for line in diff.splitlines():
            if line.startswith(("diff --git", "index ", "--- ", "+++ ", "new file", "deleted file")):
                tag = "meta"
            elif line.startswith("@@"):
                tag = "hunk"
            elif line.startswith("+"):
                tag = "add"
            elif line.startswith("-"):
                tag = "del"
            else:
                tag = ""
            chunks.append((line + "\n", (tag,) if tag else ()))
        write(diff_text, chunks)

    files_view.bind("<<TreeviewSelect>>", show_diff)

    def open_changed_file(_=None):
        root = quiet_root()
        chosen = files_view.selection()
        if root and chosen and os.name == "nt":
            target = root / state["changes"][int(chosen[0])]["path"]
            if target.exists():
                os.startfile(str(target))  # noqa: S606 - user-initiated, local file

    files_view.bind("<Double-1>", open_changed_file)
    ttk.Button(changes_bar, text="↻  Refresh", command=refresh_changes).pack(side="right")

    # --- rendering a finished run -----------------------------------------
    def render_summary(record: dict, parsed: dict | None, kind: str):
        chunks = []
        parsed = parsed or {}
        errors = parsed.get("errors") or []
        warnings = parsed.get("warnings") or []
        if kind == "prepare":
            chunks.append(("Context bundle\n", ("h1",)))
            chunks.append(("This is exactly what the agent receives. Nothing in the project was changed.\n\n",
                           ("muted",)))
            chunks.append((parsed.get("body") or "(empty)", ("mono",)))
        elif kind == "init":
            chunks.append(("Project initialized\n" if not errors else "Initialization failed\n", ("h1",)))
            chunks.append(("Generated .ai-context/, AGENTS.md / CLAUDE.md sections and agent integrations. "
                           "See Live log for every file written.\n", ("muted",)))
        else:
            summary = record.get("summary") or parsed.get("agent_text") or ""
            chunks.append(("Agent report\n", ("h1",)))
            if summary:
                chunks += markdown_chunks(summary.strip())
            elif parsed.get("body"):
                chunks.append(("The agent output could not be parsed; raw output:\n", ("muted",)))
                chunks.append((parsed["body"][-6000:] + "\n", ("mono",)))
            else:
                chunks.append(("No report from the agent.\n", ("muted",)))
            denials = parsed.get("denials") or [{"tool": t, "input": {}} for t in record.get("permission_denials") or []]
            if denials:
                chunks.append((f"Blocked by permissions ({len(denials)})\n", ("h2",)))
                chunks.append(("The agent wanted to do these but was not allowed. Nothing was applied for them.\n",
                               ("muted",)))
                for denial in denials:
                    target = denial["input"].get("file_path") or denial["input"].get("command") or ""
                    chunks.append((f"•  {denial['tool']}  ", ("bullet", "warn")))
                    chunks.append((f"{target}\n", ("bullet", "mono")))
            files = record.get("changed_files") or [c["path"] for c in state["changes"]]
            if files:
                chunks.append((f"Changed files ({len(files)})\n", ("h2",)))
                for path in files[:40]:
                    chunks.append((f"•  {path}\n", ("bullet", "mono")))
                chunks.append(("Open the Changes tab to read the diff.\n", ("muted",)))
        if errors or warnings:
            chunks.append(("Messages\n", ("h2",)))
            for message in errors:
                chunks.append((f"✕  {message}\n", ("bullet", "err")))
            for message in warnings:
                chunks.append((f"!  {message}\n", ("bullet", "warn")))
        write(summary_text, chunks)

    def render_review(record: dict, parsed: dict | None):
        data = record.get("review") or {}
        text = (parsed or {}).get("review_text") or data.get("text") or ""
        role = (parsed or {}).get("review_role") or data.get("role")
        if text:
            write(review_text, [(f"{(role or 'specialist').capitalize()} review\n", ("h1",)),
                                ("Read-only reviewer; it cannot change files.\n\n", ("muted",))]
                  + markdown_chunks(text.strip()))
            result_tabs.tab(review_frame, text="Review ●")
        else:
            reason = {"skipped": "Specialist review was not requested, or the task was too small to need one.",
                      "failed": "The reviewer ran but failed.", "error": "The reviewer did not complete.",
                      "token_budget_exhausted": "Review blocked: token budget exhausted.",
                      "token_budget_exceeded": "Review blocked: token budget exceeded.",
                      "token_budget_usage_unavailable": "Review blocked: usage unavailable."}
            write(review_text, [("No review\n", ("h1",)),
                                (reason.get(data.get("status"), "Enable “Specialist review” on New task to get "
                                                                "a read-only second opinion."), ("muted",))])
            result_tabs.tab(review_frame, text="Review")

    def render_checks(record: dict):
        checks_view.delete(*checks_view.get_children())
        label, tone = _checks_summary(record)
        for i, item in enumerate(record.get("checks") or []):
            st = item.get("status", "?")
            checks_view.insert("", "end", iid=str(i), tags=({"passed": "ok", "missing": "warn"}.get(st, "err"),),
                               values=(item.get("command", "?"), st, item.get("exit_code", "—")))
        notes = {"off": "Checks were not requested for this run.",
                 "none found": "Checks were requested, but no test command was detected for the changed files. "
                               "ContextPilot reports this as a failure so an unchecked change is never shown as green."}
        note = notes.get(label, "Commands ContextPilot detected and ran after the agent finished.")
        repair_info = record.get("repair") or {}
        if repair_info.get("requested"):
            note += f"  Repair: {repair_info.get('attempted', 0)}/{repair_info['requested']} retries; {repair_info.get('status', '?')}."
        budget_info = record.get("token_budget") or {}
        if budget_info.get("limit") is not None:
            note += f"  Token budget: {budget_info.get('known_tokens', 0):,}/{budget_info['limit']:,}; {budget_info.get('status', '?')}."
            if not budget_info.get("complete"):
                note += " Usage incomplete."
        checks_note.configure(text=note)
        set_metric("checks", label, tone if tone != "muted" else None)

    def render_record(record: dict, parsed: dict | None, kind: str, exit_code: int | None = None):
        total = _tokens(record, parsed)
        set_metric("time", _duration(record.get("duration_seconds")))
        files = record.get("changed_files_count")
        set_metric("files", str(files) if isinstance(files, int) else "—")
        set_metric("tokens", _num(total))
        set_metric("turns", _turns(record, parsed))
        render_summary(record, parsed, kind)
        render_review(record, parsed)
        render_checks(record)
        task = record.get("task") or ""
        prefix = "Reply: " if record.get("kind") == "reply" else ""
        task = prefix + task
        result_title.configure(text=(task[:56] + "…") if len(task) > 56 else (task or "Agent run"))
        state["current"] = record
        state["review"] = (parsed or {}).get("review_text") or ""
        html_button.grid()
        update_reply_bar()
        when = _local_time(record.get("timestamp", ""))
        result_sub.configure(text=f"{record.get('agent', '?').capitalize()} · {record.get('mode', '?')} mode · {when}")
        agent_ok = record.get("runner_exit_code", record.get("agent_exit_code")) == 0
        label, tone = _checks_summary(record)
        if not agent_ok:
            set_badge("Agent failed", "err")
        elif record.get("permission_denials"):
            set_badge("Blocked edits", "warn")
        elif tone == "err":
            set_badge("Checks failed", "err")
        elif tone == "warn":
            set_badge("Done · no checks", "warn")
        else:
            set_badge("Completed", "ok")

    def session_for(record) -> str | None:
        if not record:
            return None
        if record.get("session_id"):
            return record["session_id"]
        root = quiet_root()
        if root and record.get("agent") == "claude" and record.get("timestamp"):
            found = find_claude_session(root, record["timestamp"])
            if found:
                record["session_id"] = found
            return found
        return None

    def update_reply_bar():
        record = state["current"]
        if state["busy"] or not record or not session_for(record):
            reply_bar.grid_remove()
            return
        asked = (record.get("summary") or "").rstrip().endswith("?")
        reply_hint.configure(text=("The agent is waiting for your answer. " if asked else "") +
                             f"Reply to {record.get('agent', 'the agent').capitalize()} — it continues the same "
                             "session with your answer.   Ctrl+Enter sends.")
        reply_bar.grid()

    def send_reply(_=None):
        record = state["current"]
        root = root_or_error()
        text = reply_input.get("1.0", "end").strip()
        if root is None or not record or state["busy"]:
            return "break"
        if not text:
            reply_input.focus_set()
            return "break"
        session = session_for(record)
        if not session:
            messagebox.showinfo("Reply", "This run has no agent session to continue.", parent=app)
            return "break"
        args = ["run", text, "--agent", record.get("agent") or agent.get(), "--resume", session]
        if check.get():
            args.append("--check")
        reply_input.delete("1.0", "end")
        start("run", root, [args], "Sending reply…", "Reply: " + (text[:50] + "…" if len(text) > 50 else text))
        return "break"

    reply_button.configure(command=send_reply)
    reply_input.bind("<Control-Return>", send_reply)

    def open_html(record=None, review_text=""):
        record = record or state["current"]
        if not record:
            return
        if not review_text and record is state["current"]:
            review_text = state["review"]
        try:
            path = write_report(record, review_text)
        except OSError as exc:
            messagebox.showerror("Report", str(exc), parent=app)
            return
        webbrowser.open(path.as_uri())
        status.set(f"Report opened in your browser: {path.name}")

    html_button.configure(command=open_html)

    # --- running -----------------------------------------------------------
    def append_log(line):
        level = log_level(line)
        tag = {"error": "err", "warn": "warn", "ok": "ok", "info": "muted"}.get(level or "", "")
        clean = strip_ansi(line)
        if clean.startswith("==>"):
            tag = "info"
        log_text.configure(state="normal")
        log_text.insert("end", clean, (tag,) if tag else ())
        if int(log_text.index("end-1c").split(".")[0]) > 6000:
            log_text.delete("1.0", "1000.0")
        log_text.see("end")
        log_text.configure(state="disabled")

    def start(kind, root, commands, label, title):
        if state["busy"]:
            return
        state.update(started=time.monotonic(), stopped=False)
        set_busy(True, label)
        write(log_text, [])
        write(summary_text, [(f"{label}\n", ("h1",)), ("Live output is streaming in the Live log tab.", ("muted",))])
        for key in metric_labels:
            set_metric(key, "—")
        result_title.configure(text=title)
        result_sub.configure(text=f"{root}")
        set_badge("Running", "run")
        reply_bar.grid_remove()
        html_button.grid_remove()
        state["current"] = None
        if kind == "run":
            stop_button.grid()
        show("result")
        result_tabs.select(log_frame)
        tick()
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", NO_COLOR="1")

        def job():
            chunks, code = [], 0
            for args in commands:
                try:
                    proc = subprocess.Popen(cli_command(*args), cwd=root, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                            encoding="utf-8", errors="replace", env=env, **process_options())
                except OSError as exc:
                    events.put(("line", f"[ERROR] {exc}\n"))
                    code = 1
                    break
                state["proc"] = proc
                for line in proc.stdout:
                    chunks.append(line)
                    events.put(("line", line))
                code = proc.wait()
                if code:
                    break
            state["proc"] = None
            events.put(("done", kind, code, "".join(chunks), root))

        threading.Thread(target=job, daemon=True).start()

    def stop_run():
        proc = state.get("proc")
        if proc is None or proc.poll() is not None:
            return
        if not messagebox.askyesno("Stop", "Stop the running agent? Edits it already made stay in the working tree.",
                                   parent=app):
            return
        state["stopped"] = True
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, **process_options())
        else:
            proc.terminate()

    stop_button.configure(command=stop_run)

    def finished(kind, code, output, root):
        set_busy(False)
        parsed = parse_run_output(output)
        elapsed = time.monotonic() - state["started"]
        refresh_projects()
        refresh_card()
        count = refresh_changes()
        if kind == "run" and parsed["telemetry"]:
            render_record(parsed["telemetry"], parsed, "run")
            result_tabs.select(summary_frame)
            status.set("Run finished. Review Summary and Changes.")
        elif kind == "run":
            record = {"agent": agent.get(), "duration_seconds": elapsed, "task": task_text(),
                      "checks_requested": False, "agent_exit_code": code}
            render_summary(record, parsed, "run")
            render_review({}, parsed)
            render_checks(record)
            set_metric("time", _duration(elapsed))
            set_metric("files", str(count))
            set_badge("Stopped" if state["stopped"] else "Failed", "warn" if state["stopped"] else "err")
            status.set("Run stopped." if state["stopped"] else "Run failed before the agent finished. See Summary.")
            result_tabs.select(summary_frame)
        else:
            render_summary({}, parsed, kind)
            render_review({}, None)
            set_metric("time", _duration(elapsed))
            ok = code == 0
            set_badge("Ready" if ok else "Failed", "ok" if ok else "err")
            status.set(("Context bundle ready." if kind == "prepare" else "Project initialized.") if ok
                       else "Failed. See Summary and Live log.")
            result_tabs.select(summary_frame)
            if kind == "init" and ok:
                from .dashboard import register_project
                register_project(root)
                refresh_projects()
        if state["page"] == "history":
            refresh_history()

    def poll():
        try:
            for _ in range(400):
                event = events.get_nowait()
                if event[0] == "line":
                    append_log(event[1])
                else:
                    finished(*event[1:])
        except queue.Empty:
            pass
        app.after(80, poll)

    # --- actions -----------------------------------------------------------
    def remember_options():
        prefs.update(agent=agent.get(), check=check.get(), review=review.get())
        _save_prefs(prefs)

    def init():
        root = root_or_error()
        if root is None:
            return
        if not messagebox.askyesno("Initialize", f"Initialize ContextPilot and update agent instructions in:\n{root}\n\n"
                                                 "No optional tools will be installed. Existing files are kept; "
                                                 "managed sections are updated with a backup.", parent=app):
            return
        start("init", root, list(INIT_STEPS), "Initializing project…", f"Initialize {root.name}")

    def run_task(execute=False):
        root = root_or_error()
        description = task_text()
        if root is None:
            return
        if not description:
            messagebox.showinfo("Task", "Describe the task first.", parent=app)
            task_input.focus_set()
            return
        if not (root / ".ai-context").is_dir():
            messagebox.showinfo("Initialize first", "Click “Initialize project” in the sidebar first.", parent=app)
            return
        remember_options()
        args = ["run", description, "--agent", agent.get(), "--context", context_mode.get()]
        title = (description[:70] + "…") if len(description) > 70 else description
        if execute:
            raw_budget = token_budget.get().strip()
            if raw_budget:
                try:
                    budget_value = int(raw_budget)
                    if budget_value <= 0:
                        raise ValueError
                except ValueError:
                    messagebox.showwarning("Token budget", "Enter a positive integer or leave the budget blank.", parent=app)
                    return
                args.extend(["--token-budget", str(budget_value)])
            info = project_state(root)
            if info["git"] in ("none", "no-commits"):
                messagebox.showwarning("Git required", "Running an agent needs a git repository with at least one "
                                                       "commit, so every change can be reviewed and undone.", parent=app)
                return
            if info["changed"]:
                messagebox.showwarning("Uncommitted changes", f"{info['changed']} file(s) have uncommitted changes. "
                                       "Commit or stash them first so the agent's changes can be reviewed on their "
                                       "own.", parent=app)
                return
            if not messagebox.askyesno("Run agent", f"Run {agent.get().capitalize()} in {root.name}?\n\nIt can edit "
                                       "project files (nothing is committed). Usage limits apply."
                                       + ("\nProject checks run afterwards." if check.get() or repair.get() else "")
                                       + ("\nAuto-repair can invoke the agent twice more on failing checks." if repair.get() else "")
                                       + ("\nThe token budget stops additional calls only; an active call may exceed it." if raw_budget else ""), parent=app):
                return
            args.append("--execute")
            if check.get():
                args.append("--check")
            if review.get():
                args.append("--review")
            if repair.get():
                args.extend(["--repair", "2"])
        start("run" if execute else "prepare", root, [args],
              "Running agent…" if execute else "Preparing context…", title)

    def dashboard():
        root = root_or_error()
        if root is None:
            return
        if not (root / ".ai-context").is_dir():
            messagebox.showinfo("Initialize first", "Initialize the project before opening its dashboard.", parent=app)
            return
        url = f"http://127.0.0.1:8765/?project={root}"
        try:
            with socket.create_connection(("127.0.0.1", 8765), timeout=0.3):
                webbrowser.open(url)
                status.set("Dashboard already running; opened in your browser.")
                return
        except OSError:
            pass
        try:
            process = subprocess.Popen(cli_command("dashboard", "--foreground"), cwd=root,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **process_options())
            dashboard_processes.append(process)
            status.set("Dashboard started at http://127.0.0.1:8765 (stops when this window closes).")
        except OSError as exc:
            messagebox.showerror("Dashboard", str(exc), parent=app)

    def launcher():
        try:
            path = create_launcher()
        except OSError as exc:
            messagebox.showerror("Launcher", str(exc), parent=app)
            return
        status.set(f"Launcher created: {path}")
        messagebox.showinfo("Launcher", f"Double-click this file to open ContextPilot:\n\n{path}", parent=app)

    # --- history -----------------------------------------------------------
    def refresh_history():
        runs_view.delete(*runs_view.get_children())
        history_runs.clear()
        root = quiet_root()
        if root is None:
            history_summary.configure(text="Choose an initialized project.")
            write(detail_text, [])
            return
        try:
            data = summarize_usage(root)
        except (ValueError, OSError):
            history_summary.configure(text="Could not read run history.")
            return
        history_summary.configure(text=f"{data['run_count']} run(s)  ·  {data['accepted_count']} accepted  ·  "
                                       f"{data['rejected_count']} rejected  ·  token counts are provider-reported")
        for i, record in enumerate(reversed(data["runs"])):
            iid = record.get("run_id") or f"legacy-{i}"
            history_runs[iid] = record
            checks, tone = _checks_summary(record)
            row_tone = "err" if record.get("runner_exit_code", record.get("agent_exit_code")) not in (0, None) else ("warn" if tone in ("warn", "err") else "")
            rv = record.get("review") or {}
            task_label = (record.get("task") or "—").replace("\n", " ")[:90]
            if record.get("kind") == "reply":
                task_label = "↳ " + task_label
            runs_view.insert("", "end", iid=iid, tags=(row_tone,) if row_tone else (), values=(
                _local_time(record.get("timestamp", "")), task_label,
                record.get("agent", "—"), _duration(record.get("duration_seconds")),
                record.get("changed_files_count", "—"), _num(_tokens(record)), _turns(record),
                checks, rv.get("role") or ("—" if rv.get("status") in (None, "skipped") else rv.get("status"))))
        children = runs_view.get_children()
        if children:
            runs_view.selection_set(children[0])
        else:
            write(detail_text, [("No runs yet. Run an agent from New task.", ("muted",))])

    def show_run_detail(_=None):
        chosen = runs_view.selection()
        if not chosen:
            return
        record = history_runs.get(chosen[0], {})
        rv = record.get("review") or {}
        chunks = [((record.get("task") or "Untitled run") + "\n", ("h1",)),
                  (f"{_local_time(record.get('timestamp', ''))} · {record.get('agent', '?')} · "
                   f"{_duration(record.get('duration_seconds'))} · exit {record.get('runner_exit_code', record.get('agent_exit_code', '?'))} · "
                   f"{_num(_tokens(record))} tokens · {_turns(record)} turns\n", ("muted",))]
        if record.get("summary"):
            chunks += [("Agent report\n", ("h2",))] + markdown_chunks(record["summary"].strip())
        elif not record.get("task"):
            chunks += [("\nThis run was recorded by an older ContextPilot version, which did not store the agent's "
                        "report.\n", ("muted",))]
        if record.get("permission_denials"):
            chunks += [("Blocked by permissions\n", ("h2",)),
                       (", ".join(record["permission_denials"]) + "\n", ("warn",))]
        if record.get("changed_files"):
            chunks.append(("Changed files\n", ("h2",)))
            chunks += [(f"•  {p}\n", ("bullet", "mono")) for p in record["changed_files"][:30]]
        if rv.get("text"):
            chunks += [(f"{(rv.get('role') or 'specialist').capitalize()} review\n", ("h2",))] + \
                markdown_chunks(rv["text"].strip())
        if record.get("checks"):
            chunks.append(("Checks\n", ("h2",)))
            for item in record["checks"]:
                tone = "ok" if item.get("status") == "passed" else "err"
                chunks.append((f"•  {item.get('status')}  ", ("bullet", tone)))
                chunks.append((f"{item.get('command')}\n", ("bullet", "mono")))
        write(detail_text, chunks)

    runs_view.bind("<<TreeviewSelect>>", show_run_detail)

    def open_in_result(_=None):
        chosen = runs_view.selection()
        if not chosen or state["busy"]:
            return
        render_record(history_runs.get(chosen[0], {}), None, "run")
        write(log_text, [("Live log is only available for runs started in this window.", ("muted",))])
        refresh_changes()
        show("result")
        result_tabs.select(summary_frame)

    runs_view.bind("<Double-1>", open_in_result)

    def feedback(accepted):
        root = root_or_error()
        rows = runs_view.selection()
        if root is None or not rows:
            messagebox.showinfo("Feedback", "Select a run first.", parent=app)
            return
        if not any(r.get("run_id") == rows[0] for r in summarize_usage(root)["runs"]):
            refresh_history()
            messagebox.showinfo("Feedback", "Select a run in this project (legacy runs are view-only).", parent=app)
            return
        note = simpledialog.askstring("Reviewed feedback", "Enter a short reusable decision or lesson (no secrets). "
                                      "It will be retrieved for matching future tasks.", parent=app)
        if note is None:
            return
        try:
            approve_feedback(root, rows[0], note, accepted)
            refresh_history()
            status.set("Reviewed feedback saved locally.")
        except (ValueError, OSError) as exc:
            messagebox.showerror("Feedback", str(exc), parent=app)

    # --- wiring ------------------------------------------------------------
    def add_button(container, text, command, style_name="TButton", side_fill=False, **pack):
        button = ttk.Button(container, text=text, command=command, style=style_name)
        if side_fill:
            button.grid(row=len(container.grid_slaves()), column=0, sticky="ew", pady=px(1))
        else:
            button.pack(side="left", padx=(0, px(8)), **pack)
        buttons.append(button)
        return button

    add_button(side_actions, "Initialize project", init, "Side.TButton", side_fill=True)
    add_button(side_actions, "Open web dashboard", dashboard, "Side.TButton", side_fill=True)
    add_button(side_actions, "Create desktop launcher", launcher, "Side.TButton", side_fill=True)
    add_button(task_buttons, "Prepare context", lambda: run_task(False))
    add_button(task_buttons, "▶  Run agent", lambda: run_task(True), "Accent.TButton")
    add_button(history_buttons, "Open in Result", open_in_result)
    add_button(history_buttons, "Open as HTML",
               lambda: open_html(history_runs.get((runs_view.selection() or [""])[0])))
    add_button(history_buttons, "✓  Accept + save lesson", lambda: feedback(True))
    add_button(history_buttons, "✕  Reject + save lesson", lambda: feedback(False))
    ttk.Button(history_head, text="↻  Refresh", command=refresh_history).grid(row=0, column=1, sticky="e")
    project_box.bind("<<ComboboxSelected>>", project_changed)
    project_box.bind("<Return>", project_changed)
    project_box.bind("<FocusOut>", lambda _: refresh_card())
    app.bind("<Control-Return>", lambda _: run_task(True))

    def close():
        if state["busy"]:
            if not messagebox.askyesno("ContextPilot", "A task is still running. Stop it and close?", parent=app):
                return
            proc = state.get("proc")
            if proc is not None and proc.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, **process_options())
                else:
                    proc.terminate()
        for process in dashboard_processes:
            if process.poll() is None:
                process.terminate()
        app.destroy()

    app.protocol("WM_DELETE_WINDOW", close)
    refresh_projects()
    initial = prefs.get("project") or next(iter(project_box["values"] or []), "")
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir():
        initial = sys.argv[1]
    selected.set(initial)
    refresh_card()
    refresh_changes()
    write(summary_text, [("Nothing here yet\n", ("h1",)),
                         ("Results of Prepare context and Run agent appear here.", ("muted",))])
    render_review({}, None)
    show("task")
    app.after(80, poll)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
