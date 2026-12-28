"""Main WakeFlow desktop application window — modern, intuitive, DPI-aware 3-step UX."""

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
from core.models import RetryPolicy, ScheduledTask, TargetWindowMatcher, TaskStatus, WindowInfo
from core.plugin_loader import PluginLoader
from core.registry import ActionRegistry, CompositeWindowProvider
from core.scheduler import SchedulerService
from platform_win.win32_defs import get_dpi_scale
from ui.datetime_picker import InlineDateTimePicker, format_countdown, format_friendly_datetime
from ui.dialogs import TaskDetailsDialog
from ui.param_form import ActionParamForm
from ui.theme import PALETTE, Theme


def _default_schedule_time() -> datetime:
    target = datetime.now().replace(hour=4, minute=20, second=0, microsecond=0)
    if target <= datetime.now():
        target += timedelta(days=1)
    return target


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
        self._tasks_cache: list[ScheduledTask] = []
        self._task_queue: queue.Queue[list[ScheduledTask]] = queue.Queue()
        self._last_log_version = -1
        self._toast_after_id: Optional[str] = None
        self._task_name_customized = False
        self._suppress_name_trace = False
        self._last_countdown_tick = 0.0

        self.root.update_idletasks()
        if dpi_scale_override is not None:
            self._dpi_scale = max(1.0, float(dpi_scale_override))
        else:
            win_scale = get_dpi_scale(self.root.winfo_id())
            tk_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
            self._dpi_scale = max(win_scale, tk_scale)

        self.theme = Theme(self.root, dpi_scale=self._dpi_scale, is_windows=self.is_windows)
        self.tree_rowheight = self.theme.tree_rowheight
        self._body_font = self.theme.font_body

        settings = self.store.load_settings()
        self._system_awake_var = tk.BooleanVar(value=bool(settings.get("system_awake", True)))
        self._display_awake_var = tk.BooleanVar(value=bool(settings.get("display_awake", False)))
        self._show_tips_var = tk.BooleanVar(value=bool(settings.get("show_tips", True)))
        self._include_hidden_var = tk.BooleanVar(value=False)
        self._filter_var = tk.StringVar()
        self._win_count_var = tk.StringVar(value="0 windows")
        self._task_name_var = tk.StringVar(value="")
        self._action_label_var = tk.StringVar()
        self._target_label_var = tk.StringVar(value="None selected")

        self._retry_enabled_var = tk.BooleanVar(value=False)
        self._max_attempts_var = tk.StringVar(value="4")
        self._retry_delay_var = tk.StringVar(value="600")
        self._retry_pattern_var = tk.StringVar(value="usage limit|rate limit|429|try again later|timed out")
        self._fallback_match_var = tk.BooleanVar(value=True)

        self._task_filter_status_var = tk.StringVar(value="all")
        self._task_search_var = tk.StringVar()
        self._log_level_var = tk.StringVar(value="ALL")
        self._log_search_var = tk.StringVar()
        self._log_autoscroll_var = tk.BooleanVar(value=True)

        self._next_run_var = tk.StringVar(value="No upcoming task")
        self._awake_badge_var = tk.StringVar(value="")
        self._toast_var = tk.StringVar(value="Ready.")

        self._task_name_var.trace_add("write", self._on_task_name_typed)
        self._filter_var.trace_add("write", lambda *_: self._populate_window_tree())
        self._task_search_var.trace_add("write", lambda *_: self._render_tasks(self._tasks_cache))
        self._log_search_var.trace_add("write", lambda *_: self._refresh_logs(force=True))

        self._configure_window()
        self._build_ui()

        self._apply_keep_awake()
        self._toggle_tip_banner(persist=False)
        self._toggle_retry_panel()

        self.scheduler.subscribe(lambda snapshot: self._task_queue.put(snapshot))
        self._refresh_actions_dropdown()
        self.refresh_windows()
        self._tasks_cache = self.scheduler.list_tasks()
        self._render_tasks(self._tasks_cache)
        self._refresh_logs(force=True)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_after_id: Optional[str] = self.root.after(250, self._poll_ui)

    def _px(self, value: int) -> int:
        return self.theme.px(value)

    def _configure_window(self) -> None:
        self.root.title("WakeFlow — Keep Awake & Automate Windows")
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        target_w = min(self._px(1280), max(920, screen_w - 40))
        target_h = min(self._px(820), max(620, screen_h - 80))
        self.root.geometry(f"{target_w}x{target_h}")
        self.root.minsize(min(self._px(960), screen_w - 40), min(self._px(600), screen_h - 80))

    def _build_ui(self) -> None:
        c = PALETTE
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        # Row 0: Clean Fluent-inspired header bar
        header = tk.Frame(
            self.root,
            bg=c.surface,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=self._px(16),
            pady=self._px(10),
        )
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(3, weight=1)

        brand = tk.Frame(header, bg=c.surface)
        brand.grid(row=0, column=0, sticky="w", padx=(0, self._px(20)))
        tk.Label(brand, text="WakeFlow", font=self.theme.font_title, bg=c.surface, fg=c.text).pack(side="left")
        tk.Label(
            brand,
            text="  Keep Awake & Task Scheduler",
            font=self.theme.font_hint,
            bg=c.surface,
            fg=c.text_muted,
        ).pack(side="left", pady=(self._px(4), 0))

        # Keep-awake pill controls
        awake_box = tk.Frame(
            header,
            bg=c.surface_alt,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=self._px(10),
            pady=self._px(4),
        )
        awake_box.grid(row=0, column=1, sticky="w")
        ttk.Checkbutton(
            awake_box,
            text="Keep System Awake",
            variable=self._system_awake_var,
            command=self._apply_keep_awake,
            style="TCheckbutton",
        ).pack(side="left", padx=(0, self._px(10)))
        ttk.Checkbutton(
            awake_box,
            text="Keep Display On",
            variable=self._display_awake_var,
            command=self._apply_keep_awake,
            style="TCheckbutton",
        ).pack(side="left", padx=(0, self._px(10)))
        self._awake_badge = tk.Label(
            awake_box,
            textvariable=self._awake_badge_var,
            font=self.theme.font_chip,
            bg=c.success_soft,
            fg=c.success,
            padx=self._px(8),
            pady=self._px(2),
        )
        self._awake_badge.pack(side="left")

        # Next task countdown pill + quick Stop button
        next_wrap = tk.Frame(header, bg=c.surface)
        next_wrap.grid(row=0, column=3, sticky="e", padx=(self._px(10), self._px(10)))
        self._next_pill = tk.Label(
            next_wrap,
            textvariable=self._next_run_var,
            font=self.theme.font_chip,
            bg=c.surface_muted,
            fg=c.text_secondary,
            padx=self._px(10),
            pady=self._px(4),
        )
        self._next_pill.pack(side="left")
        self._stop_all_hdr_btn = tk.Button(
            next_wrap,
            text="■ Stop",
            font=self.theme.font_chip,
            bg=c.danger_soft,
            fg=c.danger,
            activebackground="#fee2e2",
            activeforeground=c.danger,
            relief="solid",
            bd=1,
            padx=self._px(8),
            pady=self._px(2),
            cursor="hand2",
            command=self._stop_all_tasks,
        )
        # Shown automatically when a task is pending, retrying, or running.

        # Header right actions
        right_hdr = tk.Frame(header, bg=c.surface)
        right_hdr.grid(row=0, column=4, sticky="e")
        ttk.Button(right_hdr, text="? Tips", style="Ghost.TButton", command=self._show_tips_toggle).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(right_hdr, text="↻ Reload Plugins", style="Ghost.TButton", command=self._reload_plugins).pack(
            side="left"
        )

        # Row 1: Dismissible tips banner
        self._banner_wrap = tk.Frame(
            self.root,
            bg=c.warning_soft if self.is_windows else c.info_soft,
            highlightbackground="#fde68a" if self.is_windows else "#bfdbfe",
            highlightthickness=1,
            padx=self._px(12),
            pady=self._px(6),
        )
        self._banner_wrap.grid(row=1, column=0, sticky="ew", padx=self._px(12), pady=(self._px(8), 0))
        self._banner_wrap.columnconfigure(0, weight=1)
        tip_text = (
            "Tip: Plug into AC power & keep the lid open. Windows lock screen (Win+L) blocks simulated typing — "
            "for overnight Codex CLI runs, use '[Codex CLI] Resume Codex Session' (Run in Background) so it works even while locked."
            if self.is_windows
            else "Dev/Preview Mode (non-Windows): Using mock windows & input controller. Win32 APIs activate automatically on Windows."
        )
        self._banner_lbl = tk.Label(
            self._banner_wrap,
            text=tip_text,
            bg=c.warning_soft if self.is_windows else c.info_soft,
            fg="#78350f" if self.is_windows else "#1e3a8a",
            font=self.theme.font_hint,
            anchor="w",
            justify="left",
        )
        self._banner_lbl.grid(row=0, column=0, sticky="ew")
        self._banner_wrap.bind(
            "<Configure>",
            lambda e: self._banner_lbl.configure(wraplength=max(self._px(300), e.width - self._px(48))),
        )
        tk.Button(
            self._banner_wrap,
            text="×",
            font=self.theme.font_bold,
            bg=c.warning_soft if self.is_windows else c.info_soft,
            fg="#78350f" if self.is_windows else "#1e3a8a",
            relief="flat",
            bd=0,
            cursor="hand2",
            command=self._dismiss_tips,
        ).grid(row=0, column=1, padx=(self._px(8), 0))

        # Row 2: Main notebook
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=2, column=0, sticky="nsew", padx=self._px(12), pady=(self._px(8), self._px(4)))

        self._build_windows_and_schedule_tab()
        self._build_tasks_tab()
        self._build_logs_tab()

        # Row 3: Non-intrusive toast / status bar
        self._toast_bar = tk.Frame(
            self.root,
            bg=c.surface,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=self._px(14),
            pady=self._px(6),
        )
        self._toast_bar.grid(row=3, column=0, sticky="ew", padx=self._px(12), pady=(0, self._px(8)))
        self._toast_lbl = tk.Label(
            self._toast_bar,
            textvariable=self._toast_var,
            font=self.theme.font_hint,
            bg=c.surface,
            fg=c.text_secondary,
            anchor="w",
        )
        self._toast_lbl.pack(side="left", fill="x", expand=True)
        self._toast_action_btn = ttk.Button(
            self._toast_bar,
            text="View Tasks →",
            style="Ghost.TButton",
            command=lambda: self.notebook.select(1),
        )
        # Hidden until a task is scheduled.

    def _make_card(self, parent: tk.Misc, step: str, title: str, right_widget_factory=None) -> tuple[tk.Frame, ttk.Frame]:
        c = PALETTE
        outer = tk.Frame(
            parent,
            bg=c.surface,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=self._px(14),
            pady=self._px(12),
        )
        hdr = tk.Frame(outer, bg=c.surface)
        hdr.pack(fill="x", pady=(0, self._px(8)))
        ttk.Label(hdr, text=step, style="StepBadge.TLabel").pack(side="left", padx=(0, self._px(8)))
        ttk.Label(hdr, text=title, style="SectionTitle.TLabel").pack(side="left")
        if right_widget_factory is not None:
            right_widget_factory(hdr)
        content = ttk.Frame(outer, style="Card.TFrame")
        content.pack(fill="both", expand=True)
        return outer, content

    def _build_windows_and_schedule_tab(self) -> None:
        c = PALETTE
        tab = ttk.Frame(self.notebook, padding=self._px(8))
        self.notebook.add(tab, text="  1. Windows & Schedule  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)

        paned = ttk.PanedWindow(tab, orient="horizontal")
        paned.grid(row=0, column=0, sticky="nsew")

        # --- LEFT: STEP 1 — Pick Target Window ---
        left_card, left = self._make_card(
            paned,
            "STEP 1",
            "Pick Target Window",
            right_widget_factory=lambda h: tk.Label(
                h,
                textvariable=self._win_count_var,
                font=self.theme.font_hint,
                bg=c.surface_muted,
                fg=c.text_muted,
                padx=self._px(7),
                pady=self._px(2),
            ).pack(side="right"),
        )
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        paned.add(left_card, weight=5)

        search_row = ttk.Frame(left, style="Card.TFrame")
        search_row.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, self._px(8)))
        search_row.columnconfigure(1, weight=1)
        ttk.Label(search_row, text="Search:", style="CardSecondary.TLabel").grid(row=0, column=0, padx=(0, self._px(6)))
        ttk.Entry(search_row, textvariable=self._filter_var).grid(row=0, column=1, sticky="ew")
        ttk.Button(
            search_row, text="×", width=3, style="Ghost.TButton", command=lambda: self._filter_var.set("")
        ).grid(row=0, column=2, padx=(self._px(4), self._px(6)))
        ttk.Checkbutton(
            search_row,
            text="Hidden",
            variable=self._include_hidden_var,
            command=self.refresh_windows,
        ).grid(row=0, column=3, padx=(0, self._px(6)))
        ttk.Button(search_row, text="↻ Refresh", style="Ghost.TButton", command=self.refresh_windows).grid(
            row=0, column=4
        )

        # Clean table border container
        tree_wrap = tk.Frame(left, bg=c.surface, highlightbackground=c.border, highlightthickness=1)
        tree_wrap.grid(row=1, column=0, sticky="nsew")
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)

        cols = ("process", "title", "pid", "state")
        self.win_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse")
        self.win_tree.heading("process", text="App / Process", anchor="w")
        self.win_tree.heading("title", text="Window Title", anchor="w")
        self.win_tree.heading("pid", text="PID", anchor="center")
        self.win_tree.heading("state", text="State", anchor="center")
        self.win_tree.column("process", width=self._px(165), minwidth=self._px(110), stretch=False, anchor="w")
        self.win_tree.column("title", width=self._px(260), minwidth=self._px(180), stretch=True, anchor="w")
        self.win_tree.column("pid", width=self._px(68), minwidth=self._px(52), stretch=False, anchor="center")
        self.win_tree.column("state", width=self._px(78), minwidth=self._px(60), stretch=False, anchor="center")

        self.win_tree.tag_configure("odd", background="#f8fafc")
        self.win_tree.tag_configure("even", background="#ffffff")

        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.win_tree.yview)
        xscroll = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self.win_tree.xview)
        self.win_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.win_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.win_tree.bind("<<TreeviewSelect>>", self._on_window_selected)
        self.win_tree.bind("<Double-1>", lambda _e: self._focus_selected_window())
        self.win_tree.bind("<Button-3>", self._show_window_context_menu)

        self._win_menu = tk.Menu(self.root, tearoff=0)
        self._win_menu.add_command(label="Focus Window Now", command=self._focus_selected_window)
        self._win_menu.add_separator()
        self._win_menu.add_command(label="Copy Window Title", command=lambda: self._copy_win_field("title"))
        self._win_menu.add_command(label="Copy Process Name", command=lambda: self._copy_win_field("process_name"))
        self._win_menu.add_command(label="Copy HWND", command=lambda: self._copy_win_field("handle"))

        win_footer = ttk.Frame(left, style="Card.TFrame")
        win_footer.grid(row=2, column=0, sticky="ew", pady=(self._px(8), 0))
        win_footer.columnconfigure(0, weight=1)
        self._win_detail_lbl = ttk.Label(
            win_footer,
            text="Click a window to target it. Chrome shows each window's active tab title.",
            style="CardMuted.TLabel",
            wraplength=self._px(420),
            justify="left",
        )
        self._win_detail_lbl.grid(row=0, column=0, sticky="ew")
        win_footer.bind(
            "<Configure>",
            lambda e: self._win_detail_lbl.configure(wraplength=max(self._px(180), e.width - self._px(120))),
        )
        ttk.Button(win_footer, text="Focus Now", style="Ghost.TButton", command=self._focus_selected_window).grid(
            row=0, column=1, padx=(self._px(8), 0)
        )

        # --- RIGHT: Scrollable STEP 2 + STEP 3 + Retry + Sticky Action Bar ---
        right_shell = ttk.Frame(paned)
        right_shell.columnconfigure(0, weight=1)
        right_shell.rowconfigure(0, weight=1)
        paned.add(right_shell, weight=6)

        canvas = tk.Canvas(right_shell, bg=c.bg, highlightthickness=0, borderwidth=0)
        vscroll = ttk.Scrollbar(right_shell, orient="vertical", command=canvas.yview)
        form_stack = ttk.Frame(canvas)
        form_stack.columnconfigure(0, weight=1)

        form_win = canvas.create_window((0, 0), window=form_stack, anchor="nw")
        form_stack.bind("<Configure>", lambda _e: self._on_form_configure(canvas))
        canvas.bind(
            "<Configure>",
            lambda e: (canvas.itemconfigure(form_win, width=e.width), self._update_form_wraplength(e.width)),
        )
        canvas.configure(yscrollcommand=vscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew", padx=(self._px(6), 0))
        vscroll.grid(row=0, column=1, sticky="ns")

        # Mousewheel scrolling without hijacking multiline Text editors.
        def _on_mousewheel(event: tk.Event) -> None:
            if isinstance(event.widget, tk.Text):
                return
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(1, "units")
            elif getattr(event, "delta", 0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        right_shell.bind("<Enter>", lambda _e: self.root.bind_all("<MouseWheel>", _on_mousewheel))
        right_shell.bind("<Leave>", lambda _e: self.root.unbind_all("<MouseWheel>"))
        if not self.is_windows:
            right_shell.bind(
                "<Enter>",
                lambda _e: (
                    self.root.bind_all("<Button-4>", _on_mousewheel),
                    self.root.bind_all("<Button-5>", _on_mousewheel),
                ),
                add="+",
            )
            right_shell.bind(
                "<Leave>",
                lambda _e: (
                    self.root.unbind_all("<Button-4>"),
                    self.root.unbind_all("<Button-5>"),
                ),
                add="+",
            )

        # Card A: STEP 2 — Action & Parameters
        step2_card, step2 = self._make_card(form_stack, "STEP 2", "Choose Action & Settings")
        step2_card.grid(row=0, column=0, sticky="ew", pady=(0, self._px(10)))
        step2.columnconfigure(1, weight=1)
        pad_r = self._px(12)

        ttk.Label(step2, text="Task name", style="Card.TLabel").grid(row=0, column=0, sticky="w", padx=(0, pad_r), pady=self._px(4))
        ttk.Entry(step2, textvariable=self._task_name_var).grid(row=0, column=1, sticky="ew", pady=self._px(4))

        ttk.Label(step2, text="Target window", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, pad_r), pady=self._px(4))
        self._target_lbl = tk.Label(
            step2,
            textvariable=self._target_label_var,
            font=self.theme.font_bold,
            bg=c.surface_alt,
            fg=c.primary,
            anchor="w",
            justify="left",
            padx=self._px(8),
            pady=self._px(4),
            wraplength=self._px(420),
        )
        self._target_lbl.grid(row=1, column=1, sticky="ew", pady=self._px(4))

        ttk.Label(step2, text="Action", style="Card.TLabel").grid(row=2, column=0, sticky="w", padx=(0, pad_r), pady=self._px(4))
        self._action_combo = ttk.Combobox(step2, textvariable=self._action_label_var, state="readonly")
        self._action_combo.grid(row=2, column=1, sticky="ew", pady=self._px(4))
        self._action_combo.bind("<<ComboboxSelected>>", self._on_action_changed)

        self._action_desc_lbl = ttk.Label(
            step2,
            text="",
            style="CardMuted.TLabel",
            wraplength=self._px(420),
            justify="left",
        )
        self._action_desc_lbl.grid(row=3, column=1, sticky="ew", pady=(0, self._px(6)))

        divider = tk.Frame(step2, bg=c.border, height=1)
        divider.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(self._px(4), self._px(6)))

        self._param_form = ActionParamForm(step2, theme=self.theme, on_change=lambda _vals: self._on_params_changed())
        self._param_form.grid(row=5, column=0, columnspan=2, sticky="ew")

        # Card B: STEP 3 — Interactive Date & Clock Picker
        step3_card, step3 = self._make_card(form_stack, "STEP 3", "When to Run")
        step3_card.grid(row=1, column=0, sticky="ew", pady=(0, self._px(10)))
        self._datetime_picker = InlineDateTimePicker(step3, theme=self.theme, initial_dt=_default_schedule_time())
        self._datetime_picker.pack(fill="x")

        # Card C: Collapsible Auto-Retry & Safety Options
        retry_card, retry_content = self._make_card(form_stack, "OPTIONAL", "Auto-Retry & Window Safety")
        retry_card.grid(row=2, column=0, sticky="ew", pady=(0, self._px(10)))

        ttk.Checkbutton(
            retry_content,
            text="Auto-retry if this task hits a rate limit, timeout, or transient error",
            variable=self._retry_enabled_var,
            command=self._toggle_retry_panel,
        ).pack(anchor="w")

        self._retry_details = ttk.Frame(retry_content, style="Card.TFrame")
        self._retry_details.columnconfigure(1, weight=1)

        presets = ttk.Frame(self._retry_details, style="Card.TFrame")
        presets.grid(row=0, column=0, columnspan=2, sticky="w", pady=(self._px(6), self._px(4)))
        ttk.Label(presets, text="Presets:", style="CardMuted.TLabel").pack(side="left", padx=(0, self._px(6)))
        ttk.Button(
            presets,
            text="Codex / Rate Limit",
            style="Ghost.TButton",
            command=lambda: self._apply_retry_preset(4, 600, "usage limit|rate limit|429|try again later|timed out"),
        ).pack(side="left", padx=(0, self._px(5)))
        ttk.Button(
            presets,
            text="Network / Timeout",
            style="Ghost.TButton",
            command=lambda: self._apply_retry_preset(3, 120, "network|timed out|ECONNRESET|connection"),
        ).pack(side="left", padx=(0, self._px(5)))
        ttk.Button(
            presets,
            text="Any Failure",
            style="Ghost.TButton",
            command=lambda: self._apply_retry_preset(3, 300, ".*"),
        ).pack(side="left")

        ttk.Label(self._retry_details, text="Max attempts", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, pad_r), pady=self._px(3)
        )
        ttk.Spinbox(self._retry_details, from_=2, to=20, textvariable=self._max_attempts_var, width=8).grid(
            row=1, column=1, sticky="w", pady=self._px(3)
        )
        ttk.Label(self._retry_details, text="Wait between tries (sec)", style="Card.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, pad_r), pady=self._px(3)
        )
        ttk.Entry(self._retry_details, textvariable=self._retry_delay_var, width=10).grid(
            row=2, column=1, sticky="w", pady=self._px(3)
        )
        ttk.Label(self._retry_details, text="Match output regex", style="Card.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, pad_r), pady=self._px(3)
        )
        ttk.Entry(self._retry_details, textvariable=self._retry_pattern_var).grid(
            row=3, column=1, sticky="ew", pady=self._px(3)
        )

        ttk.Checkbutton(
            retry_content,
            text="If a window handle changes, fall back only when BOTH Process and Title match",
            variable=self._fallback_match_var,
        ).pack(anchor="w", pady=(self._px(8), 0))

        # Sticky bottom action bar inside right shell (always visible without scrolling!)
        sticky_bar = tk.Frame(
            right_shell,
            bg=c.surface,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=self._px(14),
            pady=self._px(10),
        )
        sticky_bar.grid(row=1, column=0, columnspan=2, sticky="ew", padx=(self._px(6), 0), pady=(self._px(8), 0))
        tk.Label(
            sticky_bar,
            text="Tip: Run 'Test in 5s' once to confirm before leaving overnight.",
            font=self.theme.font_hint,
            bg=c.surface,
            fg=c.text_muted,
        ).pack(side="left")
        ttk.Button(
            sticky_bar,
            text="Schedule Task",
            style="Primary.TButton",
            command=lambda: self._create_task(test_delay_seconds=None),
        ).pack(side="right")
        ttk.Button(
            sticky_bar,
            text="▶ Test in 5s",
            command=lambda: self._create_task(test_delay_seconds=5),
        ).pack(side="right", padx=(0, self._px(8)))

    def _build_tasks_tab(self) -> None:
        c = PALETTE
        tab = ttk.Frame(self.notebook, padding=self._px(8))
        self.notebook.add(tab, text="  2. Scheduled Tasks  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        # Filter bar
        bar = tk.Frame(tab, bg=c.surface, highlightbackground=c.border, highlightthickness=1, padx=self._px(10), pady=self._px(8))
        bar.grid(row=0, column=0, sticky="ew", pady=(0, self._px(8)))
        self._task_filter_btns: dict[str, ttk.Button] = {}
        for key, label in (
            ("all", "All"),
            ("pending", "Pending"),
            ("running", "Running"),
            ("succeeded", "Succeeded"),
            ("failed", "Failed"),
        ):
            btn = ttk.Button(
                bar,
                text=label,
                style="ChipActive.TButton" if key == "all" else "Ghost.TButton",
                command=lambda k=key: self._set_task_filter(k),
            )
            btn.pack(side="left", padx=(0, self._px(5)))
            self._task_filter_btns[key] = btn

        search_wrap = ttk.Frame(bar, style="Card.TFrame")
        search_wrap.pack(side="right")
        ttk.Label(search_wrap, text="Search:", style="CardSecondary.TLabel").pack(side="left", padx=(0, self._px(6)))
        ttk.Entry(search_wrap, textvariable=self._task_search_var, width=22).pack(side="left")

        tree_wrap = tk.Frame(tab, bg=c.surface, highlightbackground=c.border, highlightthickness=1)
        tree_wrap.grid(row=1, column=0, sticky="nsew")
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)

        cols = ("status", "name", "action", "target", "next_run", "attempts", "message")
        self.task_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse")
        headings = [
            ("status", "Status", 105, "center", False),
            ("name", "Name", 230, "w", False),
            ("action", "Action", 195, "w", False),
            ("target", "Target Window", 225, "w", False),
            ("next_run", "Scheduled Time", 160, "center", False),
            ("attempts", "Tries", 64, "center", False),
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

        self.task_tree.tag_configure(TaskStatus.SUCCEEDED.value, foreground=c.success)
        self.task_tree.tag_configure(TaskStatus.FAILED.value, foreground=c.danger)
        self.task_tree.tag_configure(TaskStatus.RETRYING.value, foreground=c.warning)
        self.task_tree.tag_configure(TaskStatus.MISSED.value, foreground=c.warning)
        self.task_tree.tag_configure(TaskStatus.RUNNING.value, foreground=c.info)
        self.task_tree.tag_configure(TaskStatus.CANCELLED.value, foreground=c.text_muted)

        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.task_tree.yview)
        xscroll = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self.task_tree.xview)
        self.task_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.task_tree.bind("<Double-1>", self._show_task_details)

        act_bar = tk.Frame(tab, bg=c.bg)
        act_bar.grid(row=2, column=0, sticky="ew", pady=(self._px(8), 0))
        ttk.Button(act_bar, text="▶ Run Now", style="Primary.TButton", command=lambda: self._run_selected_task(0)).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(act_bar, text="Test in 5s", command=lambda: self._run_selected_task(5)).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(act_bar, text="Duplicate / Edit", command=self._duplicate_selected_task).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(act_bar, text="Details", command=self._show_task_details).pack(side="left", padx=(0, self._px(6)))
        ttk.Button(act_bar, text="Cancel", command=self._cancel_selected_task).pack(side="left", padx=(0, self._px(6)))
        ttk.Button(act_bar, text="■ Stop All", command=self._stop_all_tasks).pack(side="left", padx=(0, self._px(6)))
        ttk.Button(act_bar, text="Delete", command=self._delete_selected_task).pack(side="left")
        ttk.Label(act_bar, text="Double-click any row for full details & output.", foreground=c.text_muted).pack(
            side="right"
        )

    def _build_logs_tab(self) -> None:
        c = PALETTE
        tab = ttk.Frame(self.notebook, padding=self._px(8))
        self.notebook.add(tab, text="  3. Live Logs  ")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        bar = tk.Frame(tab, bg=c.surface, highlightbackground=c.border, highlightthickness=1, padx=self._px(10), pady=self._px(8))
        bar.grid(row=0, column=0, sticky="ew", pady=(0, self._px(8)))
        self._log_level_btns: dict[str, ttk.Button] = {}
        for lvl in ("ALL", "INFO", "WARNING", "ERROR"):
            btn = ttk.Button(
                bar,
                text=lvl.title() if lvl != "ALL" else "All",
                style="ChipActive.TButton" if lvl == "ALL" else "Ghost.TButton",
                command=lambda l=lvl: self._set_log_level(l),
            )
            btn.pack(side="left", padx=(0, self._px(5)))
            self._log_level_btns[lvl] = btn

        ttk.Checkbutton(bar, text="Auto-scroll", variable=self._log_autoscroll_var).pack(
            side="left", padx=(self._px(10), 0)
        )
        search_wrap = ttk.Frame(bar, style="Card.TFrame")
        search_wrap.pack(side="right")
        ttk.Label(search_wrap, text="Filter:", style="CardSecondary.TLabel").pack(side="left", padx=(0, self._px(6)))
        ttk.Entry(search_wrap, textvariable=self._log_search_var, width=22).pack(side="left")

        log_wrap = tk.Frame(tab, bg=c.surface, highlightbackground=c.border, highlightthickness=1)
        log_wrap.grid(row=1, column=0, sticky="nsew")
        log_wrap.columnconfigure(0, weight=1)
        log_wrap.rowconfigure(0, weight=1)

        self._log_text = tk.Text(
            log_wrap,
            wrap="none",
            font=self.theme.font_mono,
            bg=c.surface,
            fg=c.text,
            state="disabled",
            relief="flat",
            padx=self._px(8),
            pady=self._px(6),
        )
        self._log_text.tag_configure("ERROR", foreground=c.danger)
        self._log_text.tag_configure("WARNING", foreground=c.warning)
        self._log_text.tag_configure("INFO", foreground=c.text_secondary)
        self._log_text.tag_configure("MUTED", foreground=c.text_muted)

        yscroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self._log_text.yview)
        xscroll = ttk.Scrollbar(log_wrap, orient="horizontal", command=self._log_text.xview)
        self._log_text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self._log_text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")

        foot = tk.Frame(tab, bg=c.bg)
        foot.grid(row=2, column=0, sticky="ew", pady=(self._px(8), 0))
        ttk.Label(foot, text=f"Log file: {self.log_dir / 'wakeflow.log'}", foreground=c.text_muted).pack(side="left")
        ttk.Button(foot, text="Open Logs Folder", command=self._open_logs_folder).pack(side="right")
        ttk.Button(foot, text="Clear View", command=self.mem_log.clear).pack(side="right", padx=(0, self._px(6)))
        ttk.Button(foot, text="↻ Reload from Disk", command=self._reload_logs_from_disk).pack(
            side="right", padx=(0, self._px(6))
        )
        ttk.Button(foot, text="Copy All", command=self._copy_logs).pack(side="right", padx=(0, self._px(6)))

    def _on_form_configure(self, canvas: tk.Canvas) -> None:
        bbox = canvas.bbox("all")
        if bbox:
            canvas.configure(scrollregion=bbox)

    def _update_form_wraplength(self, canvas_width: int) -> None:
        wrap = max(self._px(220), canvas_width - self._px(225))
        self._action_desc_lbl.configure(wraplength=wrap)
        self._target_lbl.configure(wraplength=wrap)
        self._param_form.update_wraplength(wrap)

    def _toast(self, message: str, level: str = "info", show_tasks_link: bool = False) -> None:
        c = PALETTE
        colors = {
            "info": (c.text_secondary, c.surface),
            "success": (c.success, c.success_soft),
            "warning": (c.warning, c.warning_soft),
            "error": (c.danger, c.danger_soft),
        }
        fg, bg = colors.get(level, (c.text_secondary, c.surface))
        self._toast_var.set(message)
        self._toast_bar.configure(bg=bg)
        self._toast_lbl.configure(bg=bg, fg=fg)
        if show_tasks_link:
            self._toast_action_btn.pack(side="right")
        else:
            self._toast_action_btn.pack_forget()
        if self._toast_after_id is not None:
            try:
                self.root.after_cancel(self._toast_after_id)
            except tk.TclError:
                pass
        self._toast_after_id = self.root.after(6000, self._reset_toast)

    def _reset_toast(self) -> None:
        self._toast_after_id = None
        c = PALETTE
        self._toast_bar.configure(bg=c.surface)
        self._toast_lbl.configure(bg=c.surface, fg=c.text_muted)
        self._toast_var.set("Ready.")
        self._toast_action_btn.pack_forget()

    def _show_tips_toggle(self) -> None:
        self._show_tips_var.set(not self._show_tips_var.get())
        self._toggle_tip_banner(persist=True)

    def _dismiss_tips(self) -> None:
        self._show_tips_var.set(False)
        self._toggle_tip_banner(persist=True)

    def _toggle_tip_banner(self, persist: bool = True) -> None:
        if self._show_tips_var.get():
            self._banner_wrap.grid()
        else:
            self._banner_wrap.grid_remove()
        if persist:
            settings = self.store.load_settings()
            settings["show_tips"] = self._show_tips_var.get()
            self.store.save_settings(settings)

    def _toggle_retry_panel(self) -> None:
        if self._retry_enabled_var.get():
            self._retry_details.pack(fill="x", pady=(self._px(4), self._px(4)))
        else:
            self._retry_details.pack_forget()

    def _apply_retry_preset(self, attempts: int, delay_s: int, regex: str) -> None:
        self._retry_enabled_var.set(True)
        self._max_attempts_var.set(str(attempts))
        self._retry_delay_var.set(str(delay_s))
        self._retry_pattern_var.set(regex)
        self._toggle_retry_panel()
        self._toast(f"Applied retry preset: {attempts} attempts, every {delay_s}s.", level="info")

    def _on_task_name_typed(self, *_args) -> None:
        if not self._suppress_name_trace:
            self._task_name_customized = bool(self._task_name_var.get().strip())

    def _suggest_task_name(self) -> None:
        if self._task_name_customized:
            return
        action = self._current_action()
        if action is None:
            return
        params = self._param_form.current_values()
        if action.uses_target_window(params) and self._selected_window is not None:
            short = self._selected_window.title
            if len(short) > 28:
                short = short[:27] + "…"
            suggestion = f"{action.display_name.split(' (')[0]} — {short}"
        else:
            suggestion = action.display_name.split(" (")[0]
        self._suppress_name_trace = True
        try:
            self._task_name_var.set(suggestion)
        finally:
            self._suppress_name_trace = False

    def _on_params_changed(self) -> None:
        self._update_target_label()
        self._suggest_task_name()

    def _apply_keep_awake(self) -> None:
        c = PALETTE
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
            self._awake_badge.configure(bg=c.success_soft, fg=c.success)
        elif sys_on:
            self._awake_badge_var.set("● Awake Active")
            self._awake_badge.configure(bg=c.success_soft, fg=c.success)
        else:
            self._awake_badge_var.set("○ Sleep Allowed")
            self._awake_badge.configure(bg=c.warning_soft, fg=c.warning)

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

    def _on_action_changed(self, _event=None, seed_values: Optional[dict] = None) -> None:
        action = self._current_action()
        if action is None:
            return
        self._action_desc_lbl.configure(text=action.description)
        self._param_form.render(action.parameters(), initial_values=seed_values)
        self._update_target_label()
        self._suggest_task_name()

    def _update_target_label(self) -> None:
        c = PALETTE
        action = self._current_action()
        params = self._param_form.current_values()
        if action is None:
            self._target_label_var.set("← Click a window in STEP 1 to select it")
            self._target_lbl.configure(fg=c.warning, bg=c.warning_soft)
            return

        hint = action.get_target_hint(params)
        if action.uses_target_window(params):
            if self._selected_window is not None:
                text = f"{self._selected_window.display_label}  ({hint})" if hint else self._selected_window.display_label
                self._target_label_var.set(text)
                self._target_lbl.configure(fg=c.primary, bg=c.primary_soft)
            else:
                self._target_label_var.set("← Click a window in STEP 1 to select it")
                self._target_lbl.configure(fg=c.warning, bg=c.warning_soft)
            return

        if action.has_window_mode():
            if self._selected_window is not None:
                self._target_label_var.set(f"⚠ IGNORED ('{self._selected_window.display_label}' will NOT be used). {hint}")
                self._target_lbl.configure(fg=c.warning, bg=c.warning_soft)
            else:
                self._target_label_var.set(hint)
                self._target_lbl.configure(fg=c.text_secondary, bg=c.surface_alt)
        else:
            self._target_label_var.set("(Not used — runs as its own process/window, not in the selected window)")
            if self._selected_window is not None:
                self._target_lbl.configure(fg=c.warning, bg=c.warning_soft)
            else:
                self._target_lbl.configure(fg=c.text_secondary, bg=c.surface_alt)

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
            hay = f"{win.process_name} {win.title} {win.class_name} {win.process_id}".lower()
            if query and query not in hay:
                continue
            state = "◌ Min" if win.is_minimized else "● Open"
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

        self._win_count_var.set(f"{row_idx} window" + ("" if row_idx == 1 else "s"))

    def _on_window_selected(self, _event=None) -> None:
        sel = self.win_tree.selection()
        if not sel:
            return
        win = self._window_by_iid.get(sel[0])
        if win is None:
            return
        self._selected_window = win
        self._update_target_label()
        self._suggest_task_name()
        self._win_detail_lbl.configure(
            text=f"HWND: 0x{win.handle:X}  •  Class: {win.class_name or 'n/a'}  •  Source: {win.provider}"
        )

    def _show_window_context_menu(self, event: tk.Event) -> None:
        iid = self.win_tree.identify_row(event.y)
        if iid:
            self.win_tree.selection_set(iid)
            self._on_window_selected()
            try:
                self._win_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self._win_menu.grab_release()

    def _copy_win_field(self, field_name: str) -> None:
        if self._selected_window is None:
            return
        val = getattr(self._selected_window, field_name)
        text = f"0x{val:X}" if field_name == "handle" else str(val)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._toast(f"Copied {field_name}: {text}", level="success")

    def _focus_selected_window(self) -> None:
        if self._selected_window is None:
            self._toast("Pick a window from STEP 1 first.", level="warning")
            return
        ok = self.input_controller.focus_window(self._selected_window.handle, timeout_seconds=3.0)
        if ok:
            self._toast(f"Focused '{self._selected_window.title}'.", level="success")
        else:
            self._toast(f"Could not focus '{self._selected_window.title}' (is the screen locked?).", level="warning")

    def _create_task(self, test_delay_seconds: Optional[int]) -> None:
        action = self._current_action()
        if action is None:
            self._toast("Please pick an action first.", level="error")
            return

        try:
            params = self._param_form.collect_values()
            if self._retry_enabled_var.get():
                max_attempts = max(2, int(self._max_attempts_var.get().strip()))
                retry_delay = max(1, int(self._retry_delay_var.get().strip()))
                retry_pattern = self._retry_pattern_var.get().strip()
            else:
                max_attempts = 1
                retry_delay = 60
                retry_pattern = ""

            if test_delay_seconds is not None:
                run_dt = datetime.now() + timedelta(seconds=test_delay_seconds)
            else:
                run_dt = self._datetime_picker.get_datetime()
                now = datetime.now()
                if run_dt <= now:
                    rel, _ = format_countdown(run_dt, now=now)
                    if not messagebox.askyesno(
                        "Selected time is in the past",
                        f"{format_friendly_datetime(run_dt)} was {rel}.\n\n"
                        "Click YES to run it in 5 seconds instead, or NO to pick a future time.",
                    ):
                        return
                    run_dt = now + timedelta(seconds=5)

            uses_window = action.uses_target_window(params)
            matcher = None
            if self._selected_window is not None and uses_window:
                matcher = TargetWindowMatcher(
                    handle=self._selected_window.handle,
                    process_name=self._selected_window.process_name,
                    title_contains=self._selected_window.title,
                    class_name=self._selected_window.class_name,
                    provider=self._selected_window.provider,
                    allow_fallback_match=self._fallback_match_var.get(),
                )

            validation_error = action.validate(params, matcher)
            if validation_error:
                messagebox.showerror("Could not schedule task", validation_error)
                return

            if not uses_window and action.has_window_mode() and self._selected_window is not None:
                hint = action.get_target_hint(params)
                if not messagebox.askyesno(
                    "Selected window will be ignored",
                    f"You selected:\n{self._selected_window.display_label}\n\n"
                    f"But the current mode will NOT send anything to that window.\n{hint}\n\n"
                    "Schedule anyway WITHOUT targeting that window?",
                    default=messagebox.NO,
                ):
                    return

            task = ScheduledTask(
                name=self._task_name_var.get().strip() or action.display_name,
                action_id=action.action_id,
                scheduled_at=run_dt.isoformat(timespec="seconds"),
                params=params,
                target_window=matcher,
                retry=RetryPolicy(
                    max_attempts=max_attempts,
                    delay_seconds=retry_delay,
                    retry_on_pattern=retry_pattern,
                ),
            )
            dup = self.scheduler.find_duplicate_pending(task)
            if dup is not None:
                if not messagebox.askyesno(
                    "Duplicate task already scheduled",
                    f"An identical task ('{dup.name}') is already scheduled for "
                    f"{format_friendly_datetime(dup.effective_run_time())}.\n\n"
                    "Schedule a second copy anyway?",
                    default=messagebox.NO,
                ):
                    self._datetime_picker.mark_scheduled(dup.effective_run_time())
                    self._toast(
                        f"Already scheduled: '{dup.name}' at {format_friendly_datetime(dup.effective_run_time())}.",
                        level="info",
                        show_tasks_link=True,
                    )
                    return

            self.scheduler.add_task(task)
        except Exception as exc:
            messagebox.showerror("Could not schedule task", str(exc))
            return

        self._render_tasks(self.scheduler.list_tasks())
        if test_delay_seconds is None:
            self._datetime_picker.mark_scheduled(run_dt)
        rel, _ = format_countdown(run_dt)
        self._toast(
            f"✓ Scheduled '{task.name}' — {format_friendly_datetime(run_dt)} ({rel})",
            level="success",
            show_tasks_link=True,
        )
        if test_delay_seconds is not None:
            self.notebook.select(1)

    def _reload_plugins(self) -> None:
        count, errors = self.plugin_loader.load_all(builtin_action_ids=self.builtin_action_ids)
        self._refresh_actions_dropdown()
        self.refresh_windows()
        if errors:
            detail = "\n".join(f"- {k}: {v}" for k, v in errors.items())
            messagebox.showwarning("Plugins reloaded with errors", f"Loaded {count} plugin(s).\nErrors:\n{detail}")
        else:
            self._toast(f"✓ Reloaded {count} plugin file(s) from plugins/.", level="success")

    def _set_task_filter(self, status_key: str) -> None:
        self._task_filter_status_var.set(status_key)
        for key, btn in self._task_filter_btns.items():
            btn.configure(style="ChipActive.TButton" if key == status_key else "Ghost.TButton")
        self._render_tasks(self._tasks_cache)

    def _render_tasks(self, tasks: list[ScheduledTask]) -> None:
        self._tasks_cache = list(tasks)
        pending_count = sum(1 for t in tasks if t.enabled and t.status in (TaskStatus.PENDING, TaskStatus.RETRYING, TaskStatus.RUNNING))
        tab_title = f"  2. Scheduled Tasks ({pending_count})  " if pending_count else "  2. Scheduled Tasks  "
        self.notebook.tab(1, text=tab_title)

        selected = self.task_tree.selection()
        selected_id = selected[0] if selected else None
        for iid in self.task_tree.get_children():
            self.task_tree.delete(iid)

        status_filter = self._task_filter_status_var.get()
        query = self._task_search_var.get().strip().lower()

        for task in sorted(tasks, key=lambda t: t.created_at, reverse=True):
            if status_filter == "pending" and task.status not in (TaskStatus.PENDING, TaskStatus.RETRYING):
                continue
            elif status_filter not in ("all", "pending") and task.status.value != status_filter:
                continue

            action = self.action_registry.get(task.action_id)
            action_label = action.display_name if action else task.action_id
            if action is not None:
                target_label = action.describe_target(task)
            elif task.target_window:
                target_label = f"{task.target_window.process_name}: {task.target_window.title_contains}"
            else:
                target_label = "(none)"
            if query and query not in f"{task.name} {action_label} {target_label} {task.last_message}".lower():
                continue

            try:
                sched_disp = format_friendly_datetime(task.effective_run_time())
            except Exception:
                sched_disp = task.next_run_at.replace("T", " ")

            self.task_tree.insert(
                "",
                "end",
                iid=task.id,
                values=(
                    task.status.value.upper(),
                    task.name,
                    action_label,
                    target_label,
                    sched_disp,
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
            self._toast("Select a task first.", level="warning")
            return
        if self.scheduler.run_now(task_id, delay_seconds=delay_seconds):
            self._toast("Task triggered." if delay_seconds == 0 else f"Test run scheduled in {delay_seconds}s.", level="success")
        else:
            self._toast("Task is already running or missing.", level="warning")

    def _duplicate_selected_task(self) -> None:
        task_id = self._selected_task_id()
        if not task_id:
            self._toast("Select a task to duplicate/edit.", level="warning")
            return
        task = self.scheduler.get_task(task_id)
        if task is not None:
            self._load_task_into_editor(task)

    def _load_task_into_editor(self, task: ScheduledTask) -> None:
        # Select matching action in dropdown
        for label, action in self._actions_by_label.items():
            if action.action_id == task.action_id:
                self._action_label_var.set(label)
                self._on_action_changed(seed_values=task.params)
                break
        self._suppress_name_trace = True
        try:
            self._task_name_var.set(task.name)
            self._task_name_customized = True
        finally:
            self._suppress_name_trace = False

        if task.target_window is not None:
            resolved = self.window_provider.resolve(task.target_window)
            if resolved is not None:
                self._selected_window = resolved
                self._populate_window_tree()
                self._update_target_label()

        if task.retry.max_attempts > 1:
            self._retry_enabled_var.set(True)
            self._max_attempts_var.set(str(task.retry.max_attempts))
            self._retry_delay_var.set(str(task.retry.delay_seconds))
            self._retry_pattern_var.set(task.retry.retry_on_pattern)
        else:
            self._retry_enabled_var.set(False)
        self._toggle_retry_panel()

        try:
            dt = task.effective_run_time()
            if dt > datetime.now():
                self._datetime_picker.set_datetime(dt)
        except Exception:
            pass

        self.notebook.select(0)
        self._toast(f"Loaded '{task.name}' into editor — adjust & click Schedule Task.", level="info")

    def _sync_picker_scheduled_mark(self) -> None:
        sched_val = self._datetime_picker._scheduled_value
        if sched_val is None:
            return
        still_active = any(
            t.enabled
            and t.status in (TaskStatus.PENDING, TaskStatus.RETRYING, TaskStatus.RUNNING)
            and t.effective_run_time().replace(microsecond=0) == sched_val
            for t in self.scheduler.list_tasks()
        )
        if not still_active:
            self._datetime_picker.clear_scheduled_mark()

    def _cancel_selected_task(self) -> None:
        task_id = self._selected_task_id()
        if task_id and self.scheduler.cancel_task(task_id):
            self._sync_picker_scheduled_mark()
            self._toast("Task cancelled.", level="info")

    def _delete_selected_task(self) -> None:
        task_id = self._selected_task_id()
        if task_id and self.scheduler.remove_task(task_id):
            self._sync_picker_scheduled_mark()
            self._toast("Task deleted.", level="info")

    def _show_task_details(self, _event=None) -> None:
        task_id = self._selected_task_id()
        if not task_id:
            return
        task = self.scheduler.get_task(task_id)
        if not task:
            return
        action = self.action_registry.get(task.action_id)
        action_label = action.display_name if action else task.action_id
        target_summary = (
            action.describe_target(task)
            if action is not None
            else (
                f"{task.target_window.process_name} — {task.target_window.title_contains}"
                if task.target_window
                else "(None — headless/independent)"
            )
        )
        TaskDetailsDialog(
            self.root,
            task=task,
            action_label=action_label,
            theme=self.theme,
            on_duplicate=self._load_task_into_editor,
            on_run_now=lambda tid: self.scheduler.run_now(tid, delay_seconds=0),
            target_summary=target_summary,
        )

    def _stop_all_tasks(self) -> None:
        count = self.scheduler.cancel_all_active()
        self._sync_picker_scheduled_mark()
        if count:
            self._toast(f"Stopped {count} active task(s).", level="warning")
        else:
            self._toast("No active tasks to stop.", level="info")

    def _reload_logs_from_disk(self) -> None:
        count = self.mem_log.load_from_file()
        self._refresh_logs(force=True)
        self._toast(f"Loaded {count} line(s) from wakeflow.log.", level="info")

    def _set_log_level(self, level: str) -> None:
        self._log_level_var.set(level)
        for k, btn in self._log_level_btns.items():
            btn.configure(style="ChipActive.TButton" if k == level else "Ghost.TButton")
        self._refresh_logs(force=True)

    def _refresh_logs(self, force: bool = False) -> None:
        version, records = self.mem_log.snapshot()
        if not force and version == self._last_log_version:
            return
        self._last_log_version = version

        level = self._log_level_var.get()
        query = self._log_search_var.get().strip().lower()

        self._log_text.configure(state="normal")
        self._log_text.delete("1.0", "end")

        shown = 0
        current_level = "INFO"
        for line in records:
            if "[ERROR]" in line:
                current_level = "ERROR"
            elif "[WARNING]" in line:
                current_level = "WARNING"
            elif "[INFO]" in line:
                current_level = "INFO"

            if level != "ALL" and current_level != level:
                continue
            if query and query not in line.lower():
                continue
            self._log_text.insert("end", line + "\n", current_level)
            shown += 1

        if shown == 0:
            msg = (
                "No log entries match your current filter (level / search).\n"
                if records
                else "No logs recorded yet. Click '↻ Reload from Disk' to check wakeflow.log.\n"
            )
            self._log_text.insert("end", msg, "MUTED")

        if self._log_autoscroll_var.get():
            self._log_text.see("end")
        self._log_text.configure(state="disabled")

    def _copy_logs(self) -> None:
        text = self._log_text.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._toast("Copied visible logs to clipboard.", level="success")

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
        has_running = any(t.status == TaskStatus.RUNNING for t in self._tasks_cache)
        if upcoming is None and not has_running:
            self._next_run_var.set("No upcoming task")
            self._next_pill.configure(bg=PALETTE.surface_muted, fg=PALETTE.text_muted)
            if self._stop_all_hdr_btn.winfo_ismapped():
                self._stop_all_hdr_btn.pack_forget()
        elif upcoming is not None:
            task, delta = upcoming
            secs = max(0, int(delta.total_seconds()))
            h, rem = divmod(secs, 3600)
            m, s = divmod(rem, 60)
            self._next_run_var.set(f"◷ {task.name} in {h:02d}:{m:02d}:{s:02d}")
            self._next_pill.configure(bg=PALETTE.primary_soft, fg=PALETTE.primary)
            if not self._stop_all_hdr_btn.winfo_ismapped():
                self._stop_all_hdr_btn.pack(side="left", padx=(self._px(6), 0))
        else:
            self._next_run_var.set("● Task running…")
            self._next_pill.configure(bg=PALETTE.info_soft, fg=PALETTE.info)
            if not self._stop_all_hdr_btn.winfo_ismapped():
                self._stop_all_hdr_btn.pack(side="left", padx=(self._px(6), 0))

        import time as _time

        now_mono = _time.monotonic()
        if now_mono - self._last_countdown_tick >= 1.0:
            self._last_countdown_tick = now_mono
            self._datetime_picker.tick_countdown()

        self._refresh_logs(force=False)
        self._poll_after_id = self.root.after(250, self._poll_ui)

    def _on_close(self) -> None:
        if self.scheduler.next_upcoming_task() is not None:
            if not messagebox.askyesno(
                "Active scheduled tasks",
                "You still have scheduled tasks pending. Closing WakeFlow stops the scheduler and releases keep-awake.\n\nExit anyway?",
            ):
                return
        for attr in ("_poll_after_id", "_toast_after_id"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        self.scheduler.stop()
        self.keep_awake.shutdown()
        self.root.destroy()
