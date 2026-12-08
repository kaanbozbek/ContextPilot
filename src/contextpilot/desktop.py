"""Native local project manager; no browser filesystem permissions or HTTP writes."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from .common import detect_repo_root
from .learning import approve_feedback, summarize_usage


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
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def initialize_project(root: Path) -> str:
    output = []
    for args in (("init", "--no-install", "--no-graphify", "--no-repomix"),
                 ("integrations", "--apply")):
        result = subprocess.run(cli_command(*args), cwd=root, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", timeout=300, **process_options())
        output.append(result.stdout[-15000:])
        if result.returncode:
            raise RuntimeError("\n".join(output))
    from .dashboard import register_project
    register_project(root)
    return "\n".join(output)


def main() -> int:
    try:
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox, simpledialog
    except ImportError:
        print("Tkinter unavailable. Install Python with Tcl/Tk support (standard Windows installer).", file=sys.stderr)
        return 1

    try:
        app = tk.Tk()
    except tk.TclError as exc:
        print(f"Cannot open desktop UI: {exc}", file=sys.stderr)
        return 1
    app.title("ContextPilot | Project Manager")
    app.geometry("1020x720")
    app.minsize(790, 550)
    app.columnconfigure(0, weight=1)
    app.rowconfigure(1, weight=1)
    style = ttk.Style(app)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    style.configure("Heading.TLabel", font=("Segoe UI", 16, "bold"))
    style.configure("Sub.TLabel", font=("Segoe UI", 10))
    frame = ttk.Frame(app, padding=16)
    frame.grid(row=0, column=0, sticky="ew")
    frame.columnconfigure(0, weight=1)
    ttk.Label(frame, text="ContextPilot", style="Heading.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(frame, text="Local project manager · Codex / Claude Code", style="Sub.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 12))
    selected = tk.StringVar()
    status = tk.StringVar(value="Choose a project to get started.")
    project = ttk.Combobox(frame, textvariable=selected)
    project.grid(row=2, column=0, sticky="ew", padx=(0, 8))
    from .dashboard import list_known_projects
    def refresh_projects():
        project["values"] = [r["path"] for r in list_known_projects()]
    refresh_projects()

    def browse():
        value = filedialog.askdirectory(parent=app, title="Select project root", mustexist=True)
        if value:
            selected.set(value)
            refresh_usage()
    ttk.Button(frame, text="Browse…", command=browse).grid(row=2, column=1, padx=3)
    actions = ttk.Frame(frame)
    actions.grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
    tabs = ttk.Notebook(app)
    tabs.grid(row=1, column=0, sticky="nsew", padx=16)
    task_tab = ttk.Frame(tabs, padding=12)
    usage_tab = ttk.Frame(tabs, padding=12)
    tabs.add(task_tab, text="Task workspace")
    tabs.add(usage_tab, text="Agent observability & feedback")
    task_tab.columnconfigure(0, weight=1)
    task_tab.rowconfigure(5, weight=1)
    ttk.Label(task_tab, text="Describe the task in Turkish or English").grid(row=0, column=0, sticky="w")
    task = tk.Text(task_tab, height=4, wrap="word", font=("Segoe UI", 11))
    task.grid(row=1, column=0, sticky="ew", pady=6)
    options = ttk.Frame(task_tab)
    options.grid(row=2, column=0, sticky="ew")
    agent = tk.StringVar(value="codex")
    check = tk.BooleanVar(value=True)
    review = tk.BooleanVar(value=False)
    ttk.Label(options, text="Agent").pack(side="left")
    ttk.Combobox(options, textvariable=agent, values=["codex", "claude"], state="readonly", width=10).pack(side="left", padx=6)
    ttk.Checkbutton(options, text="Run project checks", variable=check).pack(side="left", padx=6)
    ttk.Checkbutton(options, text="Optional specialist review (extra tokens)", variable=review).pack(side="left", padx=6)
    task_actions = ttk.Frame(task_tab)
    task_actions.grid(row=3, column=0, sticky="w", pady=8)
    ttk.Label(task_tab, text="Output / review findings").grid(row=4, column=0, sticky="w")
    console = tk.Text(task_tab, wrap="word", state="disabled", font=("Consolas", 10))
    console.grid(row=5, column=0, sticky="nsew")
    usage_tab.columnconfigure(0, weight=1)
    usage_tab.rowconfigure(2, weight=1)
    summary = tk.StringVar(value="No project selected.")
    ttk.Label(usage_tab, text="Recorded local agent runs", style="Heading.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(usage_tab, textvariable=summary, wraplength=900).grid(row=1, column=0, sticky="w", pady=6)
    cols = ("time", "agent", "mode", "seconds", "input", "output", "review", "checks")
    table = ttk.Treeview(usage_tab, columns=cols, show="headings", selectmode="browse")
    for col in cols:
        table.heading(col, text=col.capitalize())
        table.column(col, width=110 if col != "time" else 185, stretch=True)
    table.grid(row=2, column=0, sticky="nsew")
    footer = ttk.Frame(usage_tab)
    footer.grid(row=3, column=0, sticky="w", pady=10)
    ttk.Label(app, textvariable=status, padding=(16, 9)).grid(row=2, column=0, sticky="ew")
    events = queue.Queue()
    busy = False
    dashboard_processes = []
    buttons = []

    def output(text):
        console.configure(state="normal")
        console.delete("1.0", "end")
        console.insert("end", text[-40000:])
        console.configure(state="disabled")
        tabs.select(task_tab)

    def root_or_error():
        try:
            return project_root(selected.get())
        except (ValueError, OSError) as exc:
            messagebox.showerror("Project", str(exc), parent=app)
            return None

    def refresh_usage():
        for item in table.get_children():
            table.delete(item)
        try:
            root = project_root(selected.get())
            data = summarize_usage(root)
        except (ValueError, OSError):
            summary.set("Choose an initialized project.")
            return
        summary.set(f"Runs (last 200): {data['run_count']}   Accepted: {data['accepted_count']}   Rejected: {data['rejected_count']}   Usage: provider-reported; missing values are not zero.")
        for i, run in enumerate(reversed(data["runs"])):
            usage = run.get("usage") or {}
            rv = run.get("review") or {}
            checks = run.get("checks") or []
            table.insert("", "end", iid=run.get("run_id") or f"legacy-{i}", values=(
                run.get("timestamp", "—"), run.get("agent", "—"), run.get("mode", "—"),
                run.get("duration_seconds", "—"), usage.get("input_tokens", "—"),
                usage.get("output_tokens", "—"), rv.get("role") or rv.get("status") or "—",
                ", ".join(c.get("status", "?") for c in checks) or "—"))

    def set_busy(value):
        nonlocal busy
        busy = value
        for button in buttons:
            button.configure(state="disabled" if value else "normal")

    def worker(label, fn):
        if busy:
            return
        set_busy(True)
        status.set(label)
        def job():
            try:
                events.put((True, fn()))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                events.put((False, str(exc)))
        threading.Thread(target=job, daemon=True).start()

    def poll():
        try:
            ok, result = events.get_nowait()
            set_busy(False)
            output(result)
            status.set("Completed. Review output." if ok else "Failed. Review output.")
            refresh_projects()
            refresh_usage()
        except queue.Empty:
            pass
        app.after(150, poll)

    def init():
        root = root_or_error()
        if root is None:
            return
        if not messagebox.askyesno("Initialize", f"Initialize ContextPilot and update agent instructions in:\n{root}\n\nNo optional tools will be installed.", parent=app):
            return
        worker("Initializing selected project…", lambda: initialize_project(root))

    def run_task(execute=False):
        root = root_or_error()
        description = task.get("1.0", "end").strip()
        if root is None:
            return
        if not description:
            messagebox.showinfo("Task", "Enter a task.", parent=app)
            return
        if not (root / ".ai-context").is_dir():
            messagebox.showinfo("Initialize first", "Click Initialize project before preparing or running tasks.", parent=app)
            return
        args = ["run", description, "--agent", agent.get()]
        if execute:
            if not messagebox.askyesno("Execute agent", "Run the authenticated local agent in this trusted project? It may edit files and run permitted commands; usage limits apply. Optional checks execute project scripts.", parent=app):
                return
            args.append("--execute")
            if check.get():
                args.append("--check")
            if review.get():
                args.append("--review")
        def execute_command():
            result = subprocess.run(cli_command(*args), cwd=root, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace", timeout=3000, **process_options())
            if result.returncode:
                raise RuntimeError(result.stdout[-40000:])
            return result.stdout
        worker("Running agent…" if execute else "Preparing context…", execute_command)

    def dashboard():
        root = root_or_error()
        if root is None or not (root / ".ai-context").is_dir():
            return
        try:
            # Keep the server local. This process is stopped when this UI closes.
            process = subprocess.Popen(cli_command("dashboard", "--foreground"), cwd=root,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       **process_options())
            dashboard_processes.append(process)
            status.set("Dashboard launched; check browser at http://127.0.0.1:8765.")
        except OSError as exc:
            messagebox.showerror("Dashboard", str(exc), parent=app)

    def feedback(accepted):
        root = root_or_error()
        rows = table.selection()
        if root is None or not rows:
            return
        # Prevent feedback from being attributed to a stale selection after a project switch.
        if not any(r.get("run_id") == rows[0] for r in summarize_usage(root)["runs"]):
            refresh_usage()
            messagebox.showinfo("Feedback", "Select a run in this project (legacy runs are view-only).", parent=app)
            return
        note = simpledialog.askstring("Reviewed feedback", "Enter a short reusable decision or lesson (no secrets). It will be retrieved for matching future tasks.", parent=app)
        if note is None:
            return
        try:
            approve_feedback(root, rows[0], note, accepted)
            refresh_usage()
            status.set("Reviewed feedback saved locally.")
        except (ValueError, OSError) as exc:
            messagebox.showerror("Feedback", str(exc), parent=app)

    def add_button(container, text, command):
        button = ttk.Button(container, text=text, command=command)
        button.pack(side="left", padx=(0, 7))
        buttons.append(button)

    add_button(actions, "Initialize project", init)
    add_button(actions, "Open web dashboard", dashboard)
    add_button(actions, "Refresh history", refresh_usage)
    add_button(task_actions, "Prepare context", lambda: run_task(False))
    add_button(task_actions, "Run agent", lambda: run_task(True))
    add_button(footer, "Accept + save lesson", lambda: feedback(True))
    add_button(footer, "Reject + save lesson", lambda: feedback(False))
    project.bind("<<ComboboxSelected>>", lambda _: refresh_usage())
    project.bind("<Return>", lambda _: refresh_usage())

    def close():
        if busy:
            messagebox.showinfo("ContextPilot", "A local task is running. Wait for it to finish before closing.", parent=app)
            return
        for process in dashboard_processes:
            if process.poll() is None:
                process.terminate()
        app.destroy()

    app.protocol("WM_DELETE_WINDOW", close)
    app.after(150, poll)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
