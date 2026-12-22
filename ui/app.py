"""Main WakeFlow desktop application window (pure stdlib tkinter/ttk, DPI-aware)."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import queue
import subprocess
import sys
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk
from typing import Optional

from core.interfaces import InputController, KeepAwakeService, TaskAction, TaskStore
from core.logging_setup import MemoryLogHandler
from core.models import RetryPolicy, ScheduledTask, TargetWindowMatcher, TaskStatus, WindowInfo
from core.plugin_loader import PluginLoader
from core.registry import ActionRegistry, CompositeWindowProvider
from core.scheduler import SchedulerService
from platform_win.win32_defs import get_dpi_scale
from ui.param_form import ActionParamForm


def _default_schedule_time_str() -> str:
    """Suggest the next 04:20:00 (useful default) in YYYY-MM-DD HH:MM:SS format."""
    target = datetime.now().replace(hour=4, minute=20, second=0, microsecond=0)
    if target <= datetime.now():
        target += timedelta(days=1)
    return target.strftime("%Y-%m-%d %H:%M:%S")


def _fixed_ttk_map(style: ttk.Style, widget_style: str, option: str) -> list[tuple[str, ...]]:
    """Workaround for Tk 8.6.9+ vista theme ignoring Treeview tag foreground/background colors."""
    return [
        entry
        for entry in style.map(widget_style, query_opt=option)
        if entry[:2] != ("!disabled", "!selected")
    ]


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
        dpi_scale_override: Optional[float] = None,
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

        self.root.update_idletasks()
        if dpi_scale_override is not None:
            self._dpi_scale = max(1.0, float(dpi_scale_override))
        else:
            win_scale = get_dpi_scale(self.root.winfo_id())
            tk_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
            self._dpi_scale = max(win_scale, tk_scale)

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
        self._retry_hint_var = tk.StringVar(value="")
        self._fallback_match_var = tk.BooleanVar(value=True)
        self._next_run_var = tk.StringVar(value="Next task: none scheduled")
        self._awake_badge_var = tk.StringVar(value="")

        self._max_attempts_var.trace_add("write", lambda *_: self._update_retry_hint())
        self._retry_pattern_var.trace_add("write", lambda *_: self._update_retry_hint())

        self._init_fonts_and_style()
        self._configure_window()
        self._build_ui()

        # Apply saved keep-awake preference immediately.
        self._apply_keep_awake()

        # Wire scheduler notifications safely via thread-safe queue.
        self.scheduler.subscribe(lambda snapshot: self._task_queue.put(snapshot))
        self._refresh_actions_dropdown()
        self.refresh_windows()
        self._render_tasks(self.scheduler.list_tasks())
        self._update_retry_hint()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_after_id: Optional[str] = self.root.after(250, self._poll_ui)

    def _px(self, value: int) -> int:
        return max(1, int(round(value * self._dpi_scale)))

    def _init_fonts_and_style(self) -> None:
        default_family = tkfont.nametofont("TkDefaultFont").cget("family")
        ui_family = "Segoe UI" if self.is_windows else default_family
        mono_family = "Consolas" if self.is_windows else "DejaVu Sans Mono"

        self._body_font = tkfont.Font(root=self.root, family=ui_family, size=9)
        self._bold_font = tkfont.Font(root=self.root, family=ui_family, size=9, weight="bold")
        self._hint_font = tkfont.Font(root=self.root, family=ui_family, size=8)
        self._mono_font = tkfont.Font(root=self.root, family=mono_family, size=9)

        # Compute Treeview rowheight from real rendered font metrics so rows never clip or overlap at high DPI.
        linespace = int(self._body_font.metrics("linespace"))
        self.tree_rowheight = max(linespace + self._px(12), self._px(28))

        style = ttk.Style(self.root)
        for theme in ("vista", "xpnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        style.configure(".", font=self._body_font)
        style.configure("Primary.TButton", font=self._bold_font, padding=(self._px(12), self._px(6)))
        style.configure("Header.TLabel", font=self._bold_font)
        style.configure("BadgeOn.TLabel", foreground="#0a7a2f", font=self._bold_font)
        style.configure("BadgeOff.TLabel", foreground="#7a4b00", font=self._bold_font)
        style.configure("Treeview", font=self._body_font, rowheight=self.tree_rowheight)
        style.configure("Treeview.Heading", font=self._bold_font, padding=(self._px(6), self._px(5)))
        style.map(
            "Treeview",
            foreground=_fixed_ttk_map(style, "Treeview", "foreground"),
            background=_fixed_ttk_map(style, "Treeview", "background"),
        )

    def _configure_window(self) -> None:
        self.root.title("WakeFlow — Keep Awake & Extendable Window Scheduler")
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        target_w = min(self._px(1260), max(900, screen_w - 40))
        target_h = min(self._px(800), max(600, screen_h - 80))
        self.root.geometry(f"{target_w}x{target_h}")
        self.root.minsize(min(self._px(960), screen_w - 40), min(self._px(600), screen_h - 80))

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        # Row 0: Keep-awake control bar
        top = ttk.Frame(self.root, padding=(self._px(12), self._px(10), self._px(12), self._px(6)))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(4, weight=1)

        ttk.Checkbutton(
            top,
            text="Keep System Awake (prevent sleep)",
            variable=self._system_awake_var,
            command=self._apply_keep_awake,
        ).grid(row=0, column=0, padx=(0, self._px(14)))

        ttk.Checkbutton(
            top,
            text="Keep Display On",
            variable=self._display_awake_var,
            command=self._apply_keep_awake,
        ).grid(row=0, column=1, padx=(0, self._px(16)))

        self._awake_badge = ttk.Label(top, textvariable=self._awake_badge_var, style="BadgeOn.TLabel")
        self._awake_badge.grid(row=0, column=2, padx=(0, self._px(16)))

        ttk.Label(top, textvariable=self._next_run_var, foreground="#333333").grid(
            row=0, column=4, sticky="e", padx=(0, self._px(14))
        )
        ttk.Button(top, text="Reload Plugins", command=self._reload_plugins).grid(row=0, column=5)

        # Row 1: Honest Windows reliability banner with responsive wraplength
        mode_note = (
            "Tip: Plug into AC power & keep laptop lid open. Windows lock screen (Win+L) blocks typing into windows — "
            "for Codex CLI overnight use '[Codex CLI] Resume Codex Session' (exec_resume_headless) or 'Run Command / CLI' "
            "(headless_captured), and use 'new_terminal_window' for interactive TUIs like 'codex resume'."
            if self.is_windows
            else "Dev/Preview Mode (non-Windows): Using mock windows & mock input controller. Win32 APIs activate automatically on Windows."
        )
        self._banner = tk.Label(
            self.root,
            text=mode_note,
            bg="#fff8e1" if self.is_windows else "#e8f2ff",
            fg="#4a3b00" if self.is_windows else "#0d3b66",
            anchor="w",
            justify="left",
            padx=self._px(12),
            pady=self._px(6),
            font=self._hint_font,
        )
        self._banner.grid(row=1, column=0, sticky="ew", padx=self._px(12), pady=(0, self._px(6)))
        self._banner.bind(
            "<Configure>",
            lambda e: self._banner.configure(wraplength=max(self._px(300), e.width - self._px(24))),
        )

        # Row 2: Main notebook tabs
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=2, column=0, sticky="nsew", padx=self._px(12), pady=(0, self._px(10)))

        self._build_windows_and_schedule_tab()
        self._build_tasks_tab()
        self._build_logs_tab()

    def _build_windows_and_schedule_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=self._px(8))
        self.notebook.add(tab, text="  1. Windows & Schedule  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        # Draggable split pane so users can resize Open Windows vs Schedule Task freely.
        paned = ttk.PanedWindow(tab, orient="horizontal")
        paned.grid(row=0, column=0, sticky="nsew")

        # Left pane: open windows picker
        left = ttk.LabelFrame(paned, text="Open Windows (select a target)", padding=self._px(8))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        paned.add(left, weight=5)

        bar = ttk.Frame(left)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self._px(6)))
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Filter:").grid(row=0, column=0, padx=(0, self._px(6)))
        flt = ttk.Entry(bar, textvariable=self._filter_var)
        flt.grid(row=0, column=1, sticky="ew")
        self._filter_var.trace_add("write", lambda *_: self._populate_window_tree())
        ttk.Checkbutton(
            bar,
            text="Hidden",
            variable=self._include_hidden_var,
            command=self.refresh_windows,
        ).grid(row=0, column=2, padx=(self._px(8), self._px(4)))
        ttk.Button(bar, text="Refresh", width=9, command=self.refresh_windows).grid(row=0, column=3)

        cols = ("process", "title", "pid", "state")
        self.win_tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        self.win_tree.heading("process", text="App / Process", anchor="w")
        self.win_tree.heading("title", text="Window Title", anchor="w")
        self.win_tree.heading("pid", text="PID", anchor="center")
        self.win_tree.heading("state", text="State", anchor="center")
        self.win_tree.column("process", width=self._px(165), minwidth=self._px(110), stretch=False, anchor="w")
        self.win_tree.column("title", width=self._px(260), minwidth=self._px(180), stretch=True, anchor="w")
        self.win_tree.column("pid", width=self._px(70), minwidth=self._px(55), stretch=False, anchor="center")
        self.win_tree.column("state", width=self._px(70), minwidth=self._px(55), stretch=False, anchor="center")

        self.win_tree.tag_configure("odd", background="#f7f9fc")
        self.win_tree.tag_configure("even", background="#ffffff")

        yscroll = ttk.Scrollbar(left, orient="vertical", command=self.win_tree.yview)
        xscroll = ttk.Scrollbar(left, orient="horizontal", command=self.win_tree.xview)
        self.win_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.win_tree.grid(row=1, column=0, sticky="nsew")
        yscroll.grid(row=1, column=1, sticky="ns")
        xscroll.grid(row=2, column=0, sticky="ew")
        self.win_tree.bind("<<TreeviewSelect>>", self._on_window_selected)

        win_footer = ttk.Frame(left)
        win_footer.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(self._px(6), 0))
        win_footer.columnconfigure(0, weight=1)
        self._win_detail_lbl = ttk.Label(
            win_footer,
            text="Select a window above. (Chrome lists each window's active tab title; add tab plugins in plugins/.)",
            foreground="#555555",
            font=self._hint_font,
            wraplength=self._px(420),
            justify="left",
        )
        self._win_detail_lbl.grid(row=0, column=0, sticky="ew")
        win_footer.bind(
            "<Configure>",
            lambda e: self._win_detail_lbl.configure(wraplength=max(self._px(200), e.width - self._px(110))),
        )
        ttk.Button(win_footer, text="Focus Now", command=self._focus_selected_window).grid(
            row=0, column=1, padx=(self._px(8), 0)
        )

        # Right pane: scrollable task builder
        right_outer = ttk.LabelFrame(paned, text="Schedule Task", padding=self._px(4))
        right_outer.columnconfigure(0, weight=1)
        right_outer.rowconfigure(0, weight=1)
        paned.add(right_outer, weight=6)

        canvas = tk.Canvas(right_outer, highlightthickness=0, borderwidth=0)
        vscroll = ttk.Scrollbar(right_outer, orient="vertical", command=canvas.yview)
        form = ttk.Frame(canvas, padding=self._px(10))
        form.columnconfigure(1, weight=1)

        form_window = canvas.create_window((0, 0), window=form, anchor="nw")
        form.bind("<Configure>", lambda _e: self._on_form_configure(canvas))
        canvas.bind(
            "<Configure>",
            lambda e: (canvas.itemconfigure(form_window, width=e.width), self._update_form_wraplength(e.width)),
        )
        canvas.configure(yscrollcommand=vscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")

        # Smooth mousewheel scrolling inside right pane (without hijacking multiline Text boxes).
        def _on_mousewheel(event: tk.Event) -> None:
            if isinstance(event.widget, tk.Text):
                return
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(1, "units")
            elif getattr(event, "delta", 0):
                step = -1 if event.delta > 0 else 1
                canvas.yview_scroll(step, "units")

        right_outer.bind("<Enter>", lambda _e: self.root.bind_all("<MouseWheel>", _on_mousewheel))
        right_outer.bind("<Leave>", lambda _e: self.root.unbind_all("<MouseWheel>"))
        if not self.is_windows:
            right_outer.bind("<Enter>", lambda _e: (
                self.root.bind_all("<Button-4>", _on_mousewheel),
                self.root.bind_all("<Button-5>", _on_mousewheel),
            ), add="+")
            right_outer.bind("<Leave>", lambda _e: (
                self.root.unbind_all("<Button-4>"),
                self.root.unbind_all("<Button-5>"),
            ), add="+")

        # Task metadata
        pad_r = self._px(10)
        ttk.Label(form, text="Task name").grid(row=0, column=0, sticky="w", padx=(0, pad_r), pady=self._px(4))
        ttk.Entry(form, textvariable=self._task_name_var).grid(row=0, column=1, sticky="ew", pady=self._px(4))

        ttk.Label(form, text="Target window").grid(row=1, column=0, sticky="w", padx=(0, pad_r), pady=self._px(4))
        self._target_lbl = ttk.Label(
            form,
            textvariable=self._target_label_var,
            foreground="#0d3b66",
            wraplength=self._px(420),
            justify="left",
        )
        self._target_lbl.grid(row=1, column=1, sticky="ew", pady=self._px(4))

        ttk.Label(form, text="Action").grid(row=2, column=0, sticky="w", padx=(0, pad_r), pady=self._px(4))
        self._action_combo = ttk.Combobox(form, textvariable=self._action_label_var, state="readonly")
        self._action_combo.grid(row=2, column=1, sticky="ew", pady=self._px(4))
        self._action_combo.bind("<<ComboboxSelected>>", self._on_action_changed)

        self._action_desc_lbl = ttk.Label(
            form,
            text="",
            foreground="#555555",
            font=self._hint_font,
            wraplength=self._px(420),
            justify="left",
        )
        self._action_desc_lbl.grid(row=3, column=1, sticky="ew", pady=(0, self._px(6)))

        ttk.Separator(form, orient="horizontal").grid(row=4, column=0, columnspan=2, sticky="ew", pady=self._px(6))

        self._param_form = ActionParamForm(
            form,
            dpi_scale=self._dpi_scale,
            body_font=self._body_font,
            hint_font=self._hint_font,
            mono_font=self._mono_font,
        )
        self._param_form.grid(row=5, column=0, columnspan=2, sticky="ew")

        ttk.Separator(form, orient="horizontal").grid(row=6, column=0, columnspan=2, sticky="ew", pady=self._px(8))

        # Schedule timing
        sched_box = ttk.LabelFrame(form, text="When to run", padding=self._px(8))
        sched_box.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(0, self._px(8)))
        sched_box.columnconfigure(1, weight=1)

        ttk.Radiobutton(
            sched_box, text="Exact local time (YYYY-MM-DD HH:MM:SS)", variable=self._schedule_mode_var, value="exact"
        ).grid(row=0, column=0, sticky="w", padx=(0, self._px(8)), pady=self._px(2))
        time_row = ttk.Frame(sched_box)
        time_row.grid(row=0, column=1, sticky="w", pady=self._px(2))
        ttk.Entry(time_row, textvariable=self._exact_time_var, width=22).pack(side="left")
        ttk.Button(time_row, text="+1m", width=5, command=lambda: self._set_preset_minutes(1)).pack(
            side="left", padx=(self._px(6), 0)
        )
        ttk.Button(time_row, text="+5m", width=5, command=lambda: self._set_preset_minutes(5)).pack(
            side="left", padx=(self._px(4), 0)
        )
        ttk.Button(time_row, text="04:20", width=6, command=self._set_preset_0420).pack(
            side="left", padx=(self._px(4), 0)
        )

        ttk.Radiobutton(sched_box, text="Delay from now (minutes)", variable=self._schedule_mode_var, value="delay").grid(
            row=1, column=0, sticky="w", padx=(0, self._px(8)), pady=self._px(2)
        )
        ttk.Entry(sched_box, textvariable=self._delay_minutes_var, width=10).grid(
            row=1, column=1, sticky="w", pady=self._px(2)
        )

        # Retry & resilience
        retry_box = ttk.LabelFrame(form, text="Reliability & Retry", padding=self._px(8))
        retry_box.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(0, self._px(8)))
        retry_box.columnconfigure(1, weight=1)

        ttk.Label(retry_box, text="Max attempts").grid(row=0, column=0, sticky="w", padx=(0, self._px(8)), pady=self._px(2))
        ttk.Spinbox(retry_box, from_=1, to=20, textvariable=self._max_attempts_var, width=8).grid(
            row=0, column=1, sticky="w", pady=self._px(2)
        )

        ttk.Label(retry_box, text="Retry delay (seconds)").grid(
            row=1, column=0, sticky="w", padx=(0, self._px(8)), pady=self._px(2)
        )
        ttk.Entry(retry_box, textvariable=self._retry_delay_var, width=10).grid(
            row=1, column=1, sticky="w", pady=self._px(2)
        )

        ttk.Label(retry_box, text="Retry regex (optional)").grid(
            row=2, column=0, sticky="w", padx=(0, self._px(8)), pady=self._px(2)
        )
        ttk.Entry(retry_box, textvariable=self._retry_pattern_var).grid(row=2, column=1, sticky="ew", pady=self._px(2))
        self._retry_hint_lbl = ttk.Label(
            retry_box,
            textvariable=self._retry_hint_var,
            foreground="#666666",
            font=self._hint_font,
            wraplength=self._px(420),
            justify="left",
        )
        self._retry_hint_lbl.grid(row=3, column=1, sticky="ew")

        ttk.Checkbutton(
            retry_box,
            text="If window handle changes, fall back only when Process AND Title match",
            variable=self._fallback_match_var,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(self._px(6), 0))

        # Action buttons
        btn_row = ttk.Frame(form)
        btn_row.grid(row=9, column=0, columnspan=2, sticky="e", pady=(self._px(8), self._px(4)))
        ttk.Button(btn_row, text="Test in 5s", command=lambda: self._create_task(test_delay_seconds=5)).pack(
            side="left", padx=(0, self._px(8))
        )
        ttk.Button(
            btn_row,
            text="Schedule Task",
            style="Primary.TButton",
            command=lambda: self._create_task(test_delay_seconds=None),
        ).pack(side="left")

    def _on_form_configure(self, canvas: tk.Canvas) -> None:
        bbox = canvas.bbox("all")
        if bbox:
            canvas.configure(scrollregion=bbox)

    def _update_form_wraplength(self, canvas_width: int) -> None:
        # Reserve space for the label column and scrollbar padding.
        wrap = max(self._px(220), canvas_width - self._px(205))
        self._action_desc_lbl.configure(wraplength=wrap)
        self._target_lbl.configure(wraplength=wrap)
        self._retry_hint_lbl.configure(wraplength=wrap)
        self._param_form.update_wraplength(wrap)

    def _set_preset_minutes(self, minutes: int) -> None:
        self._schedule_mode_var.set("exact")
        self._exact_time_var.set((datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S"))

    def _set_preset_0420(self) -> None:
        self._schedule_mode_var.set("exact")
        self._exact_time_var.set(_default_schedule_time_str())

    def _update_retry_hint(self) -> None:
        pattern = self._retry_pattern_var.get().strip()
        try:
            attempts = int(self._max_attempts_var.get().strip() or "1")
        except ValueError:
            attempts = 1
        if pattern and attempts <= 1:
            self._retry_hint_var.set(
                "Note: Retries are disabled while Max attempts = 1. Set Max attempts to 4 to retry on rate limits."
            )
            if hasattr(self, "_retry_hint_lbl"):
                self._retry_hint_lbl.configure(foreground="#9a4b00")
        else:
            self._retry_hint_var.set("Example: usage limit|rate limit|429|try again later|timed out")
            if hasattr(self, "_retry_hint_lbl"):
                self._retry_hint_lbl.configure(foreground="#666666")

    def _build_tasks_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=self._px(8))
        self.notebook.add(tab, text="  2. Scheduled Tasks  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        cols = ("status", "name", "action", "target", "next_run", "attempts", "message")
        self.task_tree = ttk.Treeview(tab, columns=cols, show="headings", selectmode="browse")
        headings = [
            ("status", "Status", 105, "center", False),
            ("name", "Name", 180, "w", False),
            ("action", "Action", 200, "w", False),
            ("target", "Target Window", 200, "w", False),
            ("next_run", "Next Run", 155, "center", False),
            ("attempts", "Tries", 65, "center", False),
            ("message", "Last Result / Status", 340, "w", True),
        ]
        for col_id, label, width, anchor, stretch in headings:
            self.task_tree.heading(col_id, text=label, anchor=anchor)
            self.task_tree.column(
                col_id,
                width=self._px(width),
                minwidth=self._px(min(width, 90)),
                anchor=anchor,
                stretch=stretch,
            )

        self.task_tree.tag_configure(TaskStatus.SUCCEEDED.value, foreground="#0a7a2f")
        self.task_tree.tag_configure(TaskStatus.FAILED.value, foreground="#b42318")
        self.task_tree.tag_configure(TaskStatus.RETRYING.value, foreground="#9a4b00")
        self.task_tree.tag_configure(TaskStatus.MISSED.value, foreground="#9a4b00")
        self.task_tree.tag_configure(TaskStatus.RUNNING.value, foreground="#175cd3")
        self.task_tree.tag_configure(TaskStatus.CANCELLED.value, foreground="#667085")

        yscroll = ttk.Scrollbar(tab, orient="vertical", command=self.task_tree.yview)
        xscroll = ttk.Scrollbar(tab, orient="horizontal", command=self.task_tree.xview)
        self.task_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.task_tree.bind("<Double-1>", self._show_task_details)

        bar = ttk.Frame(tab)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(self._px(8), 0))
        ttk.Button(bar, text="Run Now", command=lambda: self._run_selected_task(0)).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(bar, text="Test in 5s", command=lambda: self._run_selected_task(5)).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(bar, text="Cancel Task", command=self._cancel_selected_task).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(bar, text="Delete Task", command=self._delete_selected_task).pack(side="left")

    def _build_logs_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=self._px(8))
        self.notebook.add(tab, text="  3. Live Logs  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        self._log_text = tk.Text(tab, wrap="none", font=self._mono_font, state="disabled")
        yscroll = ttk.Scrollbar(tab, orient="vertical", command=self._log_text.yview)
        xscroll = ttk.Scrollbar(tab, orient="horizontal", command=self._log_text.xview)
        self._log_text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self._log_text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")

        bar = ttk.Frame(tab)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(self._px(8), 0))
        ttk.Label(bar, text=f"Log file: {self.log_dir / 'wakeflow.log'}", foreground="#555555").pack(side="left")
        ttk.Button(bar, text="Clear View", command=self.mem_log.clear).pack(side="right", padx=(self._px(6), 0))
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
        if action.action_id in ("run_command", "plugin_codex_resume") and not self._retry_pattern_var.get():
            self._retry_pattern_var.set("usage limit|rate limit|429|try again later|timed out")

    def _update_target_label(self) -> None:
        action = self._current_action()
        if action is not None and not action.requires_window:
            if action.target_hint:
                if self._selected_window is not None:
                    self._target_label_var.set(f"{self._selected_window.display_label}  ({action.target_hint})")
                    self._target_lbl.configure(foreground="#0d3b66")
                else:
                    self._target_label_var.set(action.target_hint)
                    self._target_lbl.configure(foreground="#555555")
            else:
                self._target_label_var.set("(Not used — runs as its own process/window, not in the selected window)")
                self._target_lbl.configure(foreground="#9a4b00")
        elif self._selected_window is not None:
            self._target_label_var.set(self._selected_window.display_label)
            self._target_lbl.configure(foreground="#0d3b66")
        else:
            self._target_label_var.set("None selected — pick a window on the left")
            self._target_lbl.configure(foreground="#9a4b00")

    def refresh_windows(self) -> None:
        self._windows_cache = self.window_provider.list_windows(include_hidden=self._include_hidden_var.get())
        self._populate_window_tree()

    def _populate_window_tree(self) -> None:
        query = self._filter_var.get().strip().lower()
        selected_handle = self._selected_window.handle if self._selected_window else None
        for iid in self.win_tree.get_children():
            self.win_tree.delete(iid)
        self._window_by_iid.clear()

        row_idx = 0
        for win in self._windows_cache:
            hay = f"{win.process_name} {win.title} {win.class_name}".lower()
            if query and query not in hay:
                continue
            state = "Min" if win.is_minimized else "Open"
            tag = "odd" if row_idx % 2 else "even"
            iid = self.win_tree.insert(
                "",
                "end",
                values=(win.process_name, win.title, win.process_id, state),
                tags=(tag,),
            )
            self._window_by_iid[iid] = win
            row_idx += 1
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
            text=f"HWND: 0x{win.handle:X}  |  Class: {win.class_name or 'n/a'}  |  Provider: {win.provider}"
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
            if self._selected_window is not None and (action.requires_window or action.target_hint):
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
                tags=(task.status.value,),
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

        self._poll_after_id = self.root.after(250, self._poll_ui)

    def _on_close(self) -> None:
        if self.scheduler.next_upcoming_task() is not None:
            if not messagebox.askyesno(
                "Active scheduled tasks",
                "You still have scheduled tasks pending. Closing WakeFlow stops the scheduler and releases keep-awake.\n\nExit anyway?",
            ):
                return
        if self._poll_after_id is not None:
            try:
                self.root.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None
        self.scheduler.stop()
        self.keep_awake.shutdown()
        self.root.destroy()
