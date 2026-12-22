"""Main WakeFlow desktop application window (pure stdlib tkinter/ttk)."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import queue
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Optional

from core.interfaces import InputController, KeepAwakeService, TaskAction, TaskStore
from core.logging_setup import MemoryLogHandler
from core.models import RetryPolicy, ScheduledTask, TargetWindowMatcher, WindowInfo
from core.plugin_loader import PluginLoader
from core.registry import ActionRegistry, CompositeWindowProvider
from core.scheduler import SchedulerService
from ui.param_form import ActionParamForm


def _default_schedule_time_str() -> str:
    """Suggest the next 04:20:00 (useful default) in YYYY-MM-DD HH:MM:SS format."""
    target = datetime.now().replace(hour=4, minute=20, second=0, microsecond=0)
    if target <= datetime.now():
        target += timedelta(days=1)
    return target.strftime("%Y-%m-%d %H:%M:%S")


class WakeFlowApp:
    """GUI shell decoupled from core scheduler/providers/plugins."""

    def __init__(
        self,
        root: tk.Tk,
        store: TaskStore,
        action_registry: ActionRegistry,
        builtin_action_ids: set[str],
        plugin_loader: PluginLoader,
        window_provider: CompositeWindowProvider,
        input_controller: InputController,
        keep_awake: KeepAwakeService,
        scheduler: SchedulerService,
        mem_log: MemoryLogHandler,
        log_dir: Path,
        is_windows: bool,
    ) -> None:
        self.root = root
        self.store = store
        self.action_registry = action_registry
        self.builtin_action_ids = builtin_action_ids
        self.plugin_loader = plugin_loader
        self.window_provider = window_provider
        self.input_controller = input_controller
        self.keep_awake = keep_awake
        self.scheduler = scheduler
        self.mem_log = mem_log
        self.log_dir = log_dir
        self.is_windows = is_windows

        self._windows_cache: list[WindowInfo] = []
        self._window_by_iid: dict[str, WindowInfo] = {}
        self._selected_window: Optional[WindowInfo] = None
        self._actions_by_label: dict[str, TaskAction] = {}
        self._task_queue: queue.Queue[list[ScheduledTask]] = queue.Queue()
        self._last_log_version = -1

        settings = self.store.load_settings()
        self._system_awake_var = tk.BooleanVar(value=bool(settings.get("system_awake", True)))
        self._display_awake_var = tk.BooleanVar(value=bool(settings.get("display_awake", False)))
        self._include_hidden_var = tk.BooleanVar(value=False)
        self._filter_var = tk.StringVar()
        self._task_name_var = tk.StringVar(value="Scheduled Task")
        self._action_label_var = tk.StringVar()
        self._target_label_var = tk.StringVar(value="None selected")
        self._schedule_mode_var = tk.StringVar(value="exact")
        self._exact_time_var = tk.StringVar(value=_default_schedule_time_str())
        self._delay_minutes_var = tk.StringVar(value="120")
        self._max_attempts_var = tk.StringVar(value="1")
        self._retry_delay_var = tk.StringVar(value="600")
        self._retry_pattern_var = tk.StringVar(value="")
        self._fallback_match_var = tk.BooleanVar(value=True)
        self._next_run_var = tk.StringVar(value="Next task: none scheduled")
        self._awake_badge_var = tk.StringVar(value="")

        self._configure_window()
        self._build_ui()

        # Apply saved keep-awake preference immediately.
        self._apply_keep_awake()

        # Wire scheduler notifications safely via thread-safe queue.
        self.scheduler.subscribe(lambda snapshot: self._task_queue.put(snapshot))
        self._refresh_actions_dropdown()
        self.refresh_windows()
        self._render_tasks(self.scheduler.list_tasks())

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(250, self._poll_ui)

    def _configure_window(self) -> None:
        self.root.title("WakeFlow — Keep Awake & Extendable Window Scheduler")
        self.root.geometry("1160x760")
        self.root.minsize(960, 620)
        style = ttk.Style(self.root)
        for theme in ("vista", "xpnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(12, 6))
        style.configure("Header.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("BadgeOn.TLabel", foreground="#0a7a2f", font=("Segoe UI", 9, "bold"))
        style.configure("BadgeOff.TLabel", foreground="#7a4b00", font=("Segoe UI", 9, "bold"))

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        # Row 0: Keep-awake control bar
        top = ttk.Frame(self.root, padding=(12, 10, 12, 6))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(4, weight=1)

        ttk.Checkbutton(
            top,
            text="Keep System Awake (prevent sleep)",
            variable=self._system_awake_var,
            command=self._apply_keep_awake,
        ).grid(row=0, column=0, padx=(0, 14))

        ttk.Checkbutton(
            top,
            text="Keep Display On",
            variable=self._display_awake_var,
            command=self._apply_keep_awake,
        ).grid(row=0, column=1, padx=(0, 16))

        self._awake_badge = ttk.Label(top, textvariable=self._awake_badge_var, style="BadgeOn.TLabel")
        self._awake_badge.grid(row=0, column=2, padx=(0, 16))

        ttk.Label(top, textvariable=self._next_run_var, foreground="#333333").grid(row=0, column=4, sticky="e", padx=(0, 14))
        ttk.Button(top, text="Reload Plugins", command=self._reload_plugins).grid(row=0, column=5)

        # Row 1: Honest Windows reliability banner
        mode_note = (
            "Tip: Plug into AC power & keep laptop lid open. Windows lock screen (Win+L) blocks typing into windows — "
            "for Codex CLI/scripts, prefer 'Run Command / CLI' (works even while locked)."
            if self.is_windows
            else "Dev/Preview Mode (non-Windows): Using mock windows & mock input controller. Win32 APIs activate automatically on Windows."
        )
        banner = tk.Label(
            self.root,
            text=mode_note,
            bg="#fff8e1" if self.is_windows else "#e8f2ff",
            fg="#4a3b00" if self.is_windows else "#0d3b66",
            anchor="w",
            padx=12,
            pady=6,
            font=("Segoe UI", 8),
        )
        banner.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))

        # Row 2: Main notebook tabs
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 10))

        self._build_windows_and_schedule_tab()
        self._build_tasks_tab()
        self._build_logs_tab()

    def _build_windows_and_schedule_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  1. Windows & Schedule  ")
        tab.columnconfigure(0, weight=5)
        tab.columnconfigure(1, weight=6)
        tab.rowconfigure(0, weight=1)

        # Left pane: open windows picker
        left = ttk.LabelFrame(tab, text="Open Windows (select a target)", padding=8)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)

        bar = ttk.Frame(left)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Filter:").grid(row=0, column=0, padx=(0, 6))
        flt = ttk.Entry(bar, textvariable=self._filter_var)
        flt.grid(row=0, column=1, sticky="ew")
        self._filter_var.trace_add("write", lambda *_: self._populate_window_tree())
        ttk.Checkbutton(
            bar,
            text="Hidden",
            variable=self._include_hidden_var,
            command=self.refresh_windows,
        ).grid(row=0, column=2, padx=(8, 4))
        ttk.Button(bar, text="Refresh", width=8, command=self.refresh_windows).grid(row=0, column=3)

        cols = ("process", "title", "pid", "state")
        self.win_tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        self.win_tree.heading("process", text="App / Process")
        self.win_tree.heading("title", text="Window Title")
        self.win_tree.heading("pid", text="PID")
        self.win_tree.heading("state", text="State")
        self.win_tree.column("process", width=130, stretch=False)
        self.win_tree.column("title", width=260, stretch=True)
        self.win_tree.column("pid", width=55, stretch=False, anchor="e")
        self.win_tree.column("state", width=70, stretch=False, anchor="center")

        yscroll = ttk.Scrollbar(left, orient="vertical", command=self.win_tree.yview)
        self.win_tree.configure(yscrollcommand=yscroll.set)
        self.win_tree.grid(row=1, column=0, sticky="nsew")
        yscroll.grid(row=1, column=1, sticky="ns")
        self.win_tree.bind("<<TreeviewSelect>>", self._on_window_selected)

        win_footer = ttk.Frame(left)
        win_footer.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        win_footer.columnconfigure(0, weight=1)
        self._win_detail_lbl = ttk.Label(
            win_footer,
            text="Select a window above. (Chrome displays each window's active tab title; add tab plugins in plugins/.)",
            foreground="#555555",
            font=("Segoe UI", 8),
            wraplength=390,
        )
        self._win_detail_lbl.grid(row=0, column=0, sticky="w")
        ttk.Button(win_footer, text="Focus Now", command=self._focus_selected_window).grid(row=0, column=1, padx=(6, 0))

        # Right pane: scrollable task builder
        right_outer = ttk.LabelFrame(tab, text="Schedule Task", padding=4)
        right_outer.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_outer.columnconfigure(0, weight=1)
        right_outer.rowconfigure(0, weight=1)

        canvas = tk.Canvas(right_outer, highlightthickness=0)
        vscroll = ttk.Scrollbar(right_outer, orient="vertical", command=canvas.yview)
        form = ttk.Frame(canvas, padding=8)
        form.columnconfigure(1, weight=1)

        form_window = canvas.create_window((0, 0), window=form, anchor="nw")
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(form_window, width=e.width))
        canvas.configure(yscrollcommand=vscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")

        # Task metadata
        ttk.Label(form, text="Task name").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(form, textvariable=self._task_name_var).grid(row=0, column=1, sticky="ew", pady=4)

        ttk.Label(form, text="Target window").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Label(form, textvariable=self._target_label_var, foreground="#0d3b66", wraplength=380).grid(
            row=1, column=1, sticky="w", pady=4
        )

        ttk.Label(form, text="Action").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self._action_combo = ttk.Combobox(form, textvariable=self._action_label_var, state="readonly")
        self._action_combo.grid(row=2, column=1, sticky="ew", pady=4)
        self._action_combo.bind("<<ComboboxSelected>>", self._on_action_changed)

        self._action_desc_lbl = ttk.Label(form, text="", foreground="#555555", font=("Segoe UI", 8), wraplength=390)
        self._action_desc_lbl.grid(row=3, column=1, sticky="w", pady=(0, 6))

        ttk.Separator(form, orient="horizontal").grid(row=4, column=0, columnspan=2, sticky="ew", pady=6)

        self._param_form = ActionParamForm(form)
        self._param_form.grid(row=5, column=0, columnspan=2, sticky="ew")

        ttk.Separator(form, orient="horizontal").grid(row=6, column=0, columnspan=2, sticky="ew", pady=8)

        # Schedule timing
        sched_box = ttk.LabelFrame(form, text="When to run", padding=8)
        sched_box.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        sched_box.columnconfigure(1, weight=1)

        ttk.Radiobutton(
            sched_box, text="Exact local time (YYYY-MM-DD HH:MM:SS)", variable=self._schedule_mode_var, value="exact"
        ).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=2)
        ttk.Entry(sched_box, textvariable=self._exact_time_var, width=22).grid(row=0, column=1, sticky="w", pady=2)

        ttk.Radiobutton(sched_box, text="Delay from now (minutes)", variable=self._schedule_mode_var, value="delay").grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=2
        )
        ttk.Entry(sched_box, textvariable=self._delay_minutes_var, width=10).grid(row=1, column=1, sticky="w", pady=2)

        # Retry & resilience
        retry_box = ttk.LabelFrame(form, text="Reliability & Retry", padding=8)
        retry_box.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        retry_box.columnconfigure(1, weight=1)

        ttk.Label(retry_box, text="Max attempts").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=2)
        ttk.Spinbox(retry_box, from_=1, to=20, textvariable=self._max_attempts_var, width=8).grid(
            row=0, column=1, sticky="w", pady=2
        )

        ttk.Label(retry_box, text="Retry delay (seconds)").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=2)
        ttk.Entry(retry_box, textvariable=self._retry_delay_var, width=10).grid(row=1, column=1, sticky="w", pady=2)

        ttk.Label(retry_box, text="Retry regex (optional)").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=2)
        ttk.Entry(retry_box, textvariable=self._retry_pattern_var).grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Label(
            retry_box,
            text="Example: usage limit|rate limit|429|try again later|timed out",
            foreground="#666666",
            font=("Segoe UI", 8),
        ).grid(row=3, column=1, sticky="w")

        ttk.Checkbutton(
            retry_box,
            text="If window handle changes, fall back to matching Process + Title",
            variable=self._fallback_match_var,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # Action buttons
        btn_row = ttk.Frame(form)
        btn_row.grid(row=9, column=0, columnspan=2, sticky="e", pady=(8, 4))
        ttk.Button(btn_row, text="Test in 5s", command=lambda: self._create_task(test_delay_seconds=5)).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(
            btn_row,
            text="Schedule Task",
            style="Primary.TButton",
            command=lambda: self._create_task(test_delay_seconds=None),
        ).pack(side="left")

    def _build_tasks_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  2. Scheduled Tasks  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        cols = ("status", "name", "action", "target", "next_run", "attempts", "message")
        self.task_tree = ttk.Treeview(tab, columns=cols, show="headings", selectmode="browse")
        headings = [
            ("status", "Status", 90),
            ("name", "Name", 170),
            ("action", "Action", 170),
            ("target", "Target Window", 180),
            ("next_run", "Next Run", 140),
            ("attempts", "Tries", 55),
            ("message", "Last Result / Status", 300),
        ]
        for col_id, label, width in headings:
            self.task_tree.heading(col_id, text=label)
            self.task_tree.column(col_id, width=width, stretch=(col_id == "message"))

        scroll = ttk.Scrollbar(tab, orient="vertical", command=self.task_tree.yview)
        self.task_tree.configure(yscrollcommand=scroll.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.task_tree.bind("<Double-1>", self._show_task_details)

        bar = ttk.Frame(tab)
        bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(bar, text="Run Now", command=lambda: self._run_selected_task(0)).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Test in 5s", command=lambda: self._run_selected_task(5)).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Cancel Task", command=self._cancel_selected_task).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Delete Task", command=self._delete_selected_task).pack(side="left")

    def _build_logs_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  3. Live Logs  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        self._log_text = tk.Text(tab, wrap="none", font=("Consolas", 9), state="disabled")
        yscroll = ttk.Scrollbar(tab, orient="vertical", command=self._log_text.yview)
        xscroll = ttk.Scrollbar(tab, orient="horizontal", command=self._log_text.xview)
        self._log_text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self._log_text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")

        bar = ttk.Frame(tab)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Label(bar, text=f"Log file: {self.log_dir / 'wakeflow.log'}", foreground="#555555").pack(side="left")
        ttk.Button(bar, text="Clear View", command=self.mem_log.clear).pack(side="right", padx=(6, 0))
        ttk.Button(bar, text="Open Logs Folder", command=self._open_logs_folder).pack(side="right")

    def _apply_keep_awake(self) -> None:
        sys_on = self._system_awake_var.get() or self._display_awake_var.get()
        disp_on = self._display_awake_var.get()
        if disp_on and not self._system_awake_var.get():
            self._system_awake_var.set(True)
        self.keep_awake.set_enabled(system_awake=sys_on, display_awake=disp_on)
        settings = self.store.load_settings()
        settings["system_awake"] = sys_on
        settings["display_awake"] = disp_on
        self.store.save_settings(settings)

        if disp_on:
            self._awake_badge_var.set("● System + Display Awake")
            self._awake_badge.configure(style="BadgeOn.TLabel")
        elif sys_on:
            self._awake_badge_var.set("● System Awake Active")
            self._awake_badge.configure(style="BadgeOn.TLabel")
        else:
            self._awake_badge_var.set("○ Sleep Allowed")
            self._awake_badge.configure(style="BadgeOff.TLabel")

    def _refresh_actions_dropdown(self) -> None:
        actions = self.action_registry.list_actions()
        self._actions_by_label.clear()
        labels: list[str] = []
        for action in actions:
            label = f"[{action.category}] {action.display_name}"
            self._actions_by_label[label] = action
            labels.append(label)
        self._action_combo["values"] = labels
        current = self._action_label_var.get()
        if current not in self._actions_by_label and labels:
            self._action_label_var.set(labels[0])
        self._on_action_changed()

    def _current_action(self) -> Optional[TaskAction]:
        return self._actions_by_label.get(self._action_label_var.get())

    def _on_action_changed(self, _event=None) -> None:
        action = self._current_action()
        if action is None:
            return
        self._action_desc_lbl.configure(text=action.description)
        self._param_form.render(action.parameters())
        self._update_target_label()
        if action.action_id == "run_command" and not self._retry_pattern_var.get():
            self._retry_pattern_var.set("usage limit|rate limit|429|try again later|timed out")

    def _update_target_label(self) -> None:
        action = self._current_action()
        if self._selected_window is not None:
            self._target_label_var.set(self._selected_window.display_label)
        elif action is not None and not action.requires_window:
            self._target_label_var.set("(Not required for this action — runs headlessly)")
        else:
            self._target_label_var.set("None selected — pick a window on the left")

    def refresh_windows(self) -> None:
        self._windows_cache = self.window_provider.list_windows(include_hidden=self._include_hidden_var.get())
        self._populate_window_tree()

    def _populate_window_tree(self) -> None:
        query = self._filter_var.get().strip().lower()
        selected_handle = self._selected_window.handle if self._selected_window else None
        for iid in self.win_tree.get_children():
            self.win_tree.delete(iid)
        self._window_by_iid.clear()

        for win in self._windows_cache:
            hay = f"{win.process_name} {win.title} {win.class_name}".lower()
            if query and query not in hay:
                continue
            state = "Min" if win.is_minimized else "Open"
            iid = self.win_tree.insert("", "end", values=(win.process_name, win.title, win.process_id, state))
            self._window_by_iid[iid] = win
            if selected_handle and win.handle == selected_handle:
                self.win_tree.selection_set(iid)

    def _on_window_selected(self, _event=None) -> None:
        sel = self.win_tree.selection()
        if not sel:
            return
        win = self._window_by_iid.get(sel[0])
        if win is None:
            return
        self._selected_window = win
        self._update_target_label()
        self._win_detail_lbl.configure(
            text=f"HWND: 0x{win.handle:X} | Class: {win.class_name or 'n/a'} | Provider: {win.provider}"
        )

    def _focus_selected_window(self) -> None:
        if self._selected_window is None:
            messagebox.showinfo("WakeFlow", "Select a window from the list first.")
            return
        ok = self.input_controller.focus_window(self._selected_window.handle, timeout_seconds=3.0)
        if not ok:
            messagebox.showwarning("WakeFlow", f"Could not focus '{self._selected_window.title}'.")

    def _create_task(self, test_delay_seconds: Optional[int]) -> None:
        action = self._current_action()
        if action is None:
            messagebox.showerror("WakeFlow", "No action selected.")
            return

        try:
            params = self._param_form.collect_values()
            max_attempts = max(1, int(self._max_attempts_var.get().strip()))
            retry_delay = max(1, int(self._retry_delay_var.get().strip()))

            if test_delay_seconds is not None:
                run_dt = datetime.now() + timedelta(seconds=test_delay_seconds)
            elif self._schedule_mode_var.get() == "delay":
                mins = float(self._delay_minutes_var.get().strip())
                if mins < 0:
                    raise ValueError("Delay must be >= 0 minutes.")
                run_dt = datetime.now() + timedelta(minutes=mins)
            else:
                raw_time = self._exact_time_var.get().strip().replace(" ", "T")
                run_dt = datetime.fromisoformat(raw_time)

            matcher = None
            if self._selected_window is not None and action.requires_window:
                matcher = TargetWindowMatcher(
                    handle=self._selected_window.handle,
                    process_name=self._selected_window.process_name,
                    title_contains=self._selected_window.title,
                    class_name=self._selected_window.class_name,
                    provider=self._selected_window.provider,
                    allow_fallback_match=self._fallback_match_var.get(),
                )

            task = ScheduledTask(
                name=self._task_name_var.get().strip() or action.display_name,
                action_id=action.action_id,
                scheduled_at=run_dt.isoformat(timespec="seconds"),
                params=params,
                target_window=matcher,
                retry=RetryPolicy(
                    max_attempts=max_attempts,
                    delay_seconds=retry_delay,
                    retry_on_pattern=self._retry_pattern_var.get().strip(),
                ),
            )
            self.scheduler.add_task(task)
        except Exception as exc:
            messagebox.showerror("Could not schedule task", str(exc))
            return

        self.notebook.select(1)
        if test_delay_seconds is not None:
            messagebox.showinfo("Test scheduled", f"'{task.name}' will run in {test_delay_seconds} seconds.")

    def _reload_plugins(self) -> None:
        count, errors = self.plugin_loader.load_all(builtin_action_ids=self.builtin_action_ids)
        self._refresh_actions_dropdown()
        self.refresh_windows()
        if errors:
            detail = "\n".join(f"- {k}: {v}" for k, v in errors.items())
            messagebox.showwarning("Plugins reloaded with errors", f"Loaded {count} plugin(s).\nErrors:\n{detail}")
        else:
            messagebox.showinfo("Plugins reloaded", f"Loaded {count} plugin file(s) from plugins/.")

    def _render_tasks(self, tasks: list[ScheduledTask]) -> None:
        selected = self.task_tree.selection()
        selected_id = selected[0] if selected else None
        for iid in self.task_tree.get_children():
            self.task_tree.delete(iid)

        for task in sorted(tasks, key=lambda t: t.created_at, reverse=True):
            action = self.action_registry.get(task.action_id)
            action_label = action.display_name if action else task.action_id
            target_label = (
                f"{task.target_window.process_name}: {task.target_window.title_contains}"
                if task.target_window
                else "(none)"
            )
            self.task_tree.insert(
                "",
                "end",
                iid=task.id,
                values=(
                    task.status.value.upper(),
                    task.name,
                    action_label,
                    target_label,
                    task.next_run_at.replace("T", " "),
                    f"{task.attempts}/{task.retry.max_attempts}",
                    task.last_message,
                ),
            )
        if selected_id and self.task_tree.exists(selected_id):
            self.task_tree.selection_set(selected_id)

    def _selected_task_id(self) -> Optional[str]:
        sel = self.task_tree.selection()
        return sel[0] if sel else None

    def _run_selected_task(self, delay_seconds: int) -> None:
        task_id = self._selected_task_id()
        if not task_id:
            return
        if not self.scheduler.run_now(task_id, delay_seconds=delay_seconds):
            messagebox.showwarning("WakeFlow", "Task is already running or missing.")

    def _cancel_selected_task(self) -> None:
        task_id = self._selected_task_id()
        if task_id:
            self.scheduler.cancel_task(task_id)

    def _delete_selected_task(self) -> None:
        task_id = self._selected_task_id()
        if task_id:
            self.scheduler.remove_task(task_id)

    def _show_task_details(self, _event=None) -> None:
        task_id = self._selected_task_id()
        if not task_id:
            return
        task = self.scheduler.get_task(task_id)
        if not task:
            return
        messagebox.showinfo(
            f"Task: {task.name}",
            f"Status: {task.status.value}\n"
            f"Action: {task.action_id}\n"
            f"Scheduled: {task.scheduled_at}\n"
            f"Next run: {task.next_run_at}\n"
            f"Attempts: {task.attempts}/{task.retry.max_attempts}\n"
            f"Last run: {task.last_run_at or 'never'}\n\n"
            f"Message:\n{task.last_message or '(none)'}",
        )

    def _open_logs_folder(self) -> None:
        path = str(self.log_dir)
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])

    def _poll_ui(self) -> None:
        latest: Optional[list[ScheduledTask]] = None
        while True:
            try:
                latest = self._task_queue.get_nowait()
            except queue.Empty:
                break
        if latest is not None:
            self._render_tasks(latest)

        upcoming = self.scheduler.next_upcoming_task()
        if upcoming is None:
            self._next_run_var.set("Next task: none scheduled")
        else:
            task, delta = upcoming
            secs = max(0, int(delta.total_seconds()))
            h, rem = divmod(secs, 3600)
            m, s = divmod(rem, 60)
            self._next_run_var.set(f"Next: {task.name} in {h:02d}:{m:02d}:{s:02d}")

        version, records = self.mem_log.snapshot()
        if version != self._last_log_version:
            self._last_log_version = version
            self._log_text.configure(state="normal")
            self._log_text.delete("1.0", "end")
            if records:
                self._log_text.insert("end", "\n".join(records) + "\n")
                self._log_text.see("end")
            self._log_text.configure(state="disabled")

        self.root.after(250, self._poll_ui)

    def _on_close(self) -> None:
        if self.scheduler.next_upcoming_task() is not None:
            if not messagebox.askyesno(
                "Active scheduled tasks",
                "You still have scheduled tasks pending. Closing WakeFlow stops the scheduler and releases keep-awake.\n\nExit anyway?",
            ):
                return
        self.scheduler.stop()
        self.keep_awake.shutdown()
        self.root.destroy()
