"""Modern scrollable TaskDetailsDialog replacing cramped system messagebox popups."""

from __future__ import annotations

import json
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from core.models import ScheduledTask, TaskStatus
from ui.datetime_picker import format_friendly_datetime
from ui.theme import PALETTE, Theme


def _status_colors(status: TaskStatus) -> tuple[str, str]:
    c = PALETTE
    mapping = {
        TaskStatus.SUCCEEDED: (c.success, c.success_soft),
        TaskStatus.FAILED: (c.danger, c.danger_soft),
        TaskStatus.RETRYING: (c.warning, c.warning_soft),
        TaskStatus.MISSED: (c.warning, c.warning_soft),
        TaskStatus.RUNNING: (c.info, c.info_soft),
        TaskStatus.PENDING: (c.primary, c.primary_soft),
        TaskStatus.CANCELLED: (c.text_muted, c.surface_muted),
    }
    return mapping.get(status, (c.text_secondary, c.surface_muted))


class TaskDetailsDialog(tk.Toplevel):
    """Shows full task metadata, parameters, and last result with quick actions."""

    def __init__(
        self,
        parent: tk.Misc,
        task: ScheduledTask,
        action_label: str,
        theme: Theme,
        on_duplicate: Callable[[ScheduledTask], None],
        on_run_now: Callable[[str], None],
        target_summary: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self.theme = theme
        c = PALETTE

        self.title(f"Task Details — {task.name}")
        self.configure(bg=c.surface)
        self.geometry(f"{theme.px(640)}x{theme.px(520)}")
        self.minsize(theme.px(480), theme.px(360))
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())

        body = tk.Frame(self, bg=c.surface, padx=theme.px(16), pady=theme.px(14))
        body.pack(fill="both", expand=True)

        # Header with title + status badge
        hdr = tk.Frame(body, bg=c.surface)
        hdr.pack(fill="x", pady=(0, theme.px(10)))
        tk.Label(hdr, text=task.name, font=theme.font_title, bg=c.surface, fg=c.text).pack(side="left")

        fg, bg = _status_colors(task.status)
        tk.Label(
            hdr,
            text=task.status.value.upper(),
            font=theme.font_chip,
            fg=fg,
            bg=bg,
            padx=theme.px(10),
            pady=theme.px(3),
        ).pack(side="right")

        # Key metadata grid
        meta = tk.Frame(
            body,
            bg=c.surface_alt,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=theme.px(12),
            pady=theme.px(10),
        )
        meta.pack(fill="x", pady=(0, theme.px(12)))
        meta.columnconfigure(1, weight=1)

        try:
            sched_str = format_friendly_datetime(task.effective_run_time())
        except Exception:
            sched_str = task.next_run_at

        if target_summary is not None:
            target_str = target_summary
        elif task.target_window:
            target_str = f"{task.target_window.process_name} — {task.target_window.title_contains}"
        else:
            target_str = "(None — headless/independent)"
        rows = [
            ("Action", action_label),
            ("Next / Scheduled", sched_str),
            ("Target Window", target_str),
            ("Attempts", f"{task.attempts} / {task.retry.max_attempts}" + (f" (retry every {task.retry.delay_seconds}s)" if task.retry.max_attempts > 1 else "")),
            ("Last Run", task.last_run_at.replace("T", " ") if task.last_run_at else "Never"),
        ]
        for idx, (k, v) in enumerate(rows):
            tk.Label(meta, text=k, font=theme.font_bold, bg=c.surface_alt, fg=c.text_secondary).grid(
                row=idx, column=0, sticky="nw", padx=(0, theme.px(12)), pady=theme.px(2)
            )
            tk.Label(meta, text=v, font=theme.font_body, bg=c.surface_alt, fg=c.text, justify="left", wraplength=theme.px(420)).grid(
                row=idx, column=1, sticky="w", pady=theme.px(2)
            )

        # Message & params viewer
        tk.Label(body, text="Last Result / Message", font=theme.font_bold, bg=c.surface, fg=c.text).pack(anchor="w")
        msg_frame = tk.Frame(body, bg=c.surface)
        msg_frame.pack(fill="both", expand=True, pady=(theme.px(4), theme.px(10)))
        detail_text = tk.Text(
            msg_frame,
            wrap="word",
            font=theme.font_mono,
            bg=c.surface_alt,
            fg=c.text,
            relief="solid",
            bd=1,
            highlightthickness=0,
            padx=theme.px(8),
            pady=theme.px(6),
        )
        scroll = ttk.Scrollbar(msg_frame, orient="vertical", command=detail_text.yview)
        detail_text.configure(yscrollcommand=scroll.set)
        parts = [task.last_message or "(no message yet)"]
        if task.last_output.strip():
            parts.append("--- Command Output ---\n" + task.last_output.strip())
        parts.append("--- Parameters ---\n" + json.dumps(task.params, indent=2))
        full_text = "\n\n".join(parts)
        detail_text.insert("1.0", full_text)
        detail_text.configure(state="disabled")
        detail_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        # Action bar
        btns = tk.Frame(body, bg=c.surface)
        btns.pack(fill="x")

        def copy_text() -> None:
            self.clipboard_clear()
            self.clipboard_append(full_text)
            copy_btn.configure(text="✓ Copied")

        copy_btn = ttk.Button(btns, text="Copy Details", style="Ghost.TButton", command=copy_text)
        copy_btn.pack(side="left")

        ttk.Button(btns, text="Close", command=self.destroy).pack(side="right")
        ttk.Button(
            btns,
            text="Run Now",
            style="Primary.TButton",
            command=lambda: (on_run_now(task.id), self.destroy()),
        ).pack(side="right", padx=(0, theme.px(8)))
        ttk.Button(
            btns,
            text="Duplicate / Edit",
            command=lambda: (on_duplicate(task), self.destroy()),
        ).pack(side="right", padx=(0, theme.px(8)))

        self.update_idletasks()
        top = parent.winfo_toplevel()
        px_x = top.winfo_rootx() + max(0, (top.winfo_width() - self.winfo_width()) // 2)
        px_y = top.winfo_rooty() + max(0, (top.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px_x}+{px_y}")
