"""Interactive Calendar + Analog Clock Date/Time Picker with click-to-type flexible input."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta
import math
import re
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from ui.theme import PALETTE, Theme


def parse_flexible_datetime(raw: str, now: Optional[datetime] = None) -> datetime:
    """Parse ISO, clock-only ('4:20 am', '16:30'), day ('tomorrow 4:15am'), or relative ('+90m', '+2h')."""
    base = now or datetime.now()
    text = " ".join(raw.strip().split())
    if not text:
        raise ValueError("Please enter a date/time (for example: 4:20 am, tomorrow 4:15am, +90m, or 2026-12-23 04:20).")

    low = text.lower()

    # Relative offsets: +30s, +5m, +2h, +1h 30m, +1d
    if low.startswith("+"):
        parts = re.findall(r"(\d+)\s*(d|day|days|h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)", low[1:])
        consumed = re.sub(
            r"(\d+)\s*(d|day|days|h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)|\s+",
            "",
            low[1:],
        )
        if not parts or consumed:
            raise ValueError(f"Couldn't understand relative time '{raw}'. Try +5m, +90m, +2h, or +1h 30m.")
        delta = timedelta()
        for num_str, unit in parts:
            n = int(num_str)
            if unit.startswith("d"):
                delta += timedelta(days=n)
            elif unit.startswith("h"):
                delta += timedelta(hours=n)
            elif unit.startswith("m"):
                delta += timedelta(minutes=n)
            else:
                delta += timedelta(seconds=n)
        return (base + delta).replace(microsecond=0)

    # Natural day + clock: 'today 23:30', 'tomorrow 4:15 am', 'tmrw 16:00'
    m_day = re.match(r"^(today|tomorrow|tmrw)\s+(.+)$", low)
    if m_day:
        day_word, time_part = m_day.group(1), m_day.group(2)
        hour, minute, second = _parse_clock_part(time_part)
        target_date = base.date() + (timedelta(days=1) if day_word in ("tomorrow", "tmrw") else timedelta())
        return datetime(target_date.year, target_date.month, target_date.day, hour, minute, second)

    # ISO-like: YYYY-MM-DD [HH:MM[:SS]] [am/pm]
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](.+)$", text)
    if m_iso:
        date_str, time_part = m_iso.group(1), m_iso.group(2)
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
        hour, minute, second = _parse_clock_part(time_part)
        return datetime(d.year, d.month, d.day, hour, minute, second)

    # Clock-only: '4:20 am', '04:20', '16:30:15', '4pm' -> rolls to tomorrow if already passed
    try:
        hour, minute, second = _parse_clock_part(low)
    except ValueError:
        raise ValueError(f"Couldn't parse '{raw}'. Try: 4:20 am, tomorrow 4:15am, +90m, or 2026-12-23 04:20.")
    candidate = datetime(base.year, base.month, base.day, hour, minute, second)
    if candidate <= base:
        candidate += timedelta(days=1)
    return candidate


def _parse_clock_part(raw: str) -> tuple[int, int, int]:
    s = raw.strip().lower()
    m = re.match(r"^(\d{1,2})(?::(\d{2})(?::(\d{2}))?)?\s*(am|pm|a\.m\.|p\.m\.)?$", s)
    if not m:
        raise ValueError(f"Invalid clock time: {raw!r}")
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    second = int(m.group(3) or 0)
    meridiem = (m.group(4) or "").replace(".", "")

    if minute > 59 or second > 59:
        raise ValueError("Minutes and seconds must be 0–59.")

    if meridiem:
        if hour < 1 or hour > 12:
            raise ValueError("12-hour clock hours must be 1–12.")
        if meridiem == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        if hour < 0 or hour > 23:
            raise ValueError("24-hour clock hours must be 0–23.")
    return hour, minute, second


def format_friendly_datetime(dt: datetime) -> str:
    """Format cleanly like 'Wed, Dec 23  •  04:20 AM' (includes seconds only when non-zero)."""
    day_part = dt.strftime("%a, %b") + f" {dt.day}"
    hour_12 = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    if dt.second:
        time_part = f"{hour_12:02d}:{dt.minute:02d}:{dt.second:02d} {ampm}"
    else:
        time_part = f"{hour_12:02d}:{dt.minute:02d} {ampm}"
    return f"{day_part}  •  {time_part}"


def format_countdown(target: datetime, now: Optional[datetime] = None) -> tuple[str, bool]:
    """Return (friendly_relative_text, is_past)."""
    base = now or datetime.now()
    total = int(round((target - base).total_seconds()))
    is_past = total < 0
    secs = abs(total)

    if secs < 2:
        return ("now", False)
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)

    if days > 0:
        span = f"{days}d {hours}h"
    elif hours > 0:
        span = f"{hours}h {minutes}m" if minutes else f"{hours}h"
    elif minutes > 0:
        span = f"{minutes}m {seconds}s" if minutes < 5 and seconds else f"{minutes}m"
    else:
        span = f"{seconds}s"

    return (f"{span} ago", True) if is_past else (f"in {span}", False)


def clock_vector_to_hour12(dx: float, dy: float) -> int:
    """Convert a canvas offset from clock center to a 12-hour dial value (1..12)."""
    angle = (math.degrees(math.atan2(dy, dx)) + 90.0) % 360.0
    idx = int(round(angle / 30.0)) % 12
    return 12 if idx == 0 else idx


def clock_vector_to_minute(dx: float, dy: float) -> int:
    """Convert a canvas offset from clock center to a minute value (0..59)."""
    angle = (math.degrees(math.atan2(dy, dx)) + 90.0) % 360.0
    return int(round(angle / 6.0)) % 60


class DateTimePickerDialog(tk.Toplevel):
    """Interactive Calendar + Analog Clock Dialog with click-to-type hour/minute readout."""

    def __init__(
        self,
        parent: tk.Misc,
        initial_dt: datetime,
        theme: Theme,
        on_apply: Callable[[datetime], None],
    ) -> None:
        super().__init__(parent)
        self.theme = theme
        self._on_apply = on_apply
        c = PALETTE

        self._selected_date = initial_dt.date()
        self._view_year = initial_dt.year
        self._view_month = initial_dt.month
        self._hour24 = initial_dt.hour
        self._minute = initial_dt.minute
        self._second = initial_dt.second
        self._clock_mode = "hour"  # "hour" | "minute"
        self._inline_editor: Optional[tk.Entry] = None

        self.title("Pick Date & Time")
        self.configure(bg=c.surface)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self._build_ui()
        self._draw_calendar()
        self._draw_clock()
        self._update_digital_and_summary()

        self.bind("<Escape>", self._on_escape)
        self.bind("<Return>", self._on_enter)

        # Center nicely over parent window
        self.update_idletasks()
        top = parent.winfo_toplevel()
        px_x = top.winfo_rootx() + max(0, (top.winfo_width() - self.winfo_width()) // 2)
        px_y = top.winfo_rooty() + max(0, (top.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px_x}+{px_y}")
        self.focus_set()

    def _px(self, v: int) -> int:
        return self.theme.px(v)

    def _build_ui(self) -> None:
        c = PALETTE
        body = tk.Frame(self, bg=c.surface, padx=self._px(16), pady=self._px(14))
        body.pack(fill="both", expand=True)

        # Two-column layout: Calendar | Analog Clock
        grid = tk.Frame(body, bg=c.surface)
        grid.pack(fill="both", expand=True)

        # --- Left: Calendar ---
        cal_card = tk.Frame(
            grid,
            bg=c.surface_alt,
            highlightbackground=c.border,
            highlightthickness=1,
            padx=self._px(12),
            pady=self._px(10),
        )
        cal_card.grid(row=0, column=0, sticky="nsew", padx=(0, self._px(14)))

        nav = tk.Frame(cal_card, bg=c.surface_alt)
        nav.pack(fill="x", pady=(0, self._px(8)))
        tk.Button(
            nav,
            text="‹",
            font=self.theme.font_section,
            bg=c.surface,
            fg=c.text,
            activebackground=c.primary_soft,
            relief="flat",
            bd=1,
            width=3,
            cursor="hand2",
            command=lambda: self._shift_month(-1),
        ).pack(side="left")
        self._month_lbl = tk.Label(nav, text="", font=self.theme.font_section, bg=c.surface_alt, fg=c.text)
        self._month_lbl.pack(side="left", expand=True)
        tk.Button(
            nav,
            text="›",
            font=self.theme.font_section,
            bg=c.surface,
            fg=c.text,
            activebackground=c.primary_soft,
            relief="flat",
            bd=1,
            width=3,
            cursor="hand2",
            command=lambda: self._shift_month(1),
        ).pack(side="right")

        self._cal_grid = tk.Frame(cal_card, bg=c.surface_alt)
        self._cal_grid.pack()

        quick_dates = tk.Frame(cal_card, bg=c.surface_alt)
        quick_dates.pack(fill="x", pady=(self._px(10), 0))
        ttk.Button(quick_dates, text="Today", style="Ghost.TButton", command=lambda: self._pick_relative_day(0)).pack(
            side="left", padx=(0, self._px(6))
        )
        ttk.Button(
            quick_dates, text="Tomorrow", style="Ghost.TButton", command=lambda: self._pick_relative_day(1)
        ).pack(side="left")

        # --- Right: Interactive Analog Clock ---
        clock_card = tk.Frame(grid, bg=c.surface, padx=self._px(4))
        clock_card.grid(row=0, column=1, sticky="nsew")

        # Big click-to-type digital readout + AM/PM toggle
        readout_row = tk.Frame(clock_card, bg=c.surface)
        readout_row.pack(pady=(0, self._px(4)))

        self._hour_box = tk.Frame(readout_row, bg=c.primary_soft, padx=self._px(8), pady=self._px(2))
        self._hour_box.pack(side="left")
        self._hour_lbl = tk.Label(
            self._hour_box,
            text="04",
            font=self.theme.font_clock_big,
            bg=c.primary_soft,
            fg=c.primary,
            width=2,
            cursor="xterm",
        )
        self._hour_lbl.pack()
        self._hour_lbl.bind("<Button-1>", lambda _e: self._on_digital_click("hour"))

        tk.Label(readout_row, text=":", font=self.theme.font_clock_big, bg=c.surface, fg=c.text_muted).pack(
            side="left", padx=self._px(2)
        )

        self._min_box = tk.Frame(readout_row, bg=c.surface_muted, padx=self._px(8), pady=self._px(2))
        self._min_box.pack(side="left")
        self._min_lbl = tk.Label(
            self._min_box,
            text="20",
            font=self.theme.font_clock_big,
            bg=c.surface_muted,
            fg=c.text,
            width=2,
            cursor="xterm",
        )
        self._min_lbl.pack()
        self._min_lbl.bind("<Button-1>", lambda _e: self._on_digital_click("minute"))

        ampm_col = tk.Frame(readout_row, bg=c.surface)
        ampm_col.pack(side="left", padx=(self._px(10), 0))
        self._am_btn = tk.Button(
            ampm_col,
            text="AM",
            font=self.theme.font_chip,
            width=4,
            relief="flat",
            cursor="hand2",
            command=lambda: self._set_ampm(False),
        )
        self._am_btn.pack(pady=(0, self._px(2)))
        self._pm_btn = tk.Button(
            ampm_col,
            text="PM",
            font=self.theme.font_chip,
            width=4,
            relief="flat",
            cursor="hand2",
            command=lambda: self._set_ampm(True),
        )
        self._pm_btn.pack()

        tk.Label(
            clock_card,
            text="Click digits to type  •  Click or drag clock dial",
            font=self.theme.font_hint,
            bg=c.surface,
            fg=c.text_muted,
        ).pack(pady=(0, self._px(6)))

        # Mode switch pills: Hour / Minute
        mode_row = tk.Frame(clock_card, bg=c.surface)
        mode_row.pack(pady=(0, self._px(6)))
        self._mode_hour_btn = ttk.Button(
            mode_row, text="Hour", style="ChipActive.TButton", command=lambda: self._set_clock_mode("hour")
        )
        self._mode_hour_btn.pack(side="left", padx=(0, self._px(6)))
        self._mode_min_btn = ttk.Button(
            mode_row, text="Minute", style="Ghost.TButton", command=lambda: self._set_clock_mode("minute")
        )
        self._mode_min_btn.pack(side="left")

        sec_wrap = tk.Frame(mode_row, bg=c.surface)
        sec_wrap.pack(side="left", padx=(self._px(12), 0))
        tk.Label(sec_wrap, text="Sec:", font=self.theme.font_hint, bg=c.surface, fg=c.text_muted).pack(side="left")
        self._sec_var = tk.StringVar(value=f"{self._second:02d}")
        sec_spin = ttk.Spinbox(sec_wrap, from_=0, to=59, textvariable=self._sec_var, width=3, command=self._sync_seconds)
        sec_spin.pack(side="left", padx=(self._px(3), 0))
        self._sec_var.trace_add("write", lambda *_: self._sync_seconds())

        # Clock canvas
        self._dial_size = self._px(228)
        self._clock_canvas = tk.Canvas(
            clock_card,
            width=self._dial_size,
            height=self._dial_size,
            bg=c.surface,
            highlightthickness=0,
            cursor="hand2",
        )
        self._clock_canvas.pack()
        self._clock_canvas.bind("<Button-1>", self._on_dial_pointer)
        self._clock_canvas.bind("<B1-Motion>", self._on_dial_pointer)
        self._clock_canvas.bind("<ButtonRelease-1>", self._on_dial_release)

        # --- Footer: live summary + action buttons ---
        sep = tk.Frame(body, bg=c.border, height=1)
        sep.pack(fill="x", pady=(self._px(12), self._px(10)))

        footer = tk.Frame(body, bg=c.surface)
        footer.pack(fill="x")
        self._summary_lbl = tk.Label(footer, text="", font=self.theme.font_bold, bg=c.surface, fg=c.text)
        self._summary_lbl.pack(side="left")

        btns = tk.Frame(footer, bg=c.surface)
        btns.pack(side="right")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=(0, self._px(8)))
        ttk.Button(btns, text="Apply Time", style="Primary.TButton", command=self._apply).pack(side="left")

    def _current_datetime(self) -> datetime:
        return datetime(
            self._selected_date.year,
            self._selected_date.month,
            self._selected_date.day,
            self._hour24,
            self._minute,
            self._second,
        )

    def _sync_seconds(self) -> None:
        raw = self._sec_var.get().strip()
        if raw.isdigit():
            val = max(0, min(59, int(raw)))
            self._second = val
            if hasattr(self, "_summary_lbl"):
                self._update_summary()

    def _shift_month(self, delta: int) -> None:
        month = self._view_month + delta
        year = self._view_year
        if month < 1:
            month = 12
            year -= 1
        elif month > 12:
            month = 1
            year += 1
        self._view_year = year
        self._view_month = month
        max_day = calendar.monthrange(year, month)[1]
        self._selected_date = self._selected_date.replace(
            year=year,
            month=month,
            day=min(self._selected_date.day, max_day),
        )
        self._draw_calendar()
        self._update_summary()

    def _pick_relative_day(self, offset_days: int) -> None:
        d = datetime.now().date() + timedelta(days=offset_days)
        self._selected_date = d
        self._view_year = d.year
        self._view_month = d.month
        self._draw_calendar()
        self._update_summary()

    def _select_day(self, day: int) -> None:
        self._selected_date = self._selected_date.replace(year=self._view_year, month=self._view_month, day=day)
        self._draw_calendar()
        self._update_summary()

    def _draw_calendar(self) -> None:
        c = PALETTE
        for w in self._cal_grid.winfo_children():
            w.destroy()

        self._month_lbl.configure(text=f"{calendar.month_name[self._view_month]} {self._view_year}")
        today = datetime.now().date()

        for col, name in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")):
            tk.Label(
                self._cal_grid,
                text=name,
                font=self.theme.font_chip,
                bg=c.surface_alt,
                fg=c.text_muted,
                width=4,
            ).grid(row=0, column=col, pady=(0, self._px(4)))

        weeks = calendar.monthcalendar(self._view_year, self._view_month)
        for row_idx, week in enumerate(weeks, start=1):
            for col_idx, day in enumerate(week):
                if day == 0:
                    tk.Label(self._cal_grid, text="", bg=c.surface_alt, width=4).grid(row=row_idx, column=col_idx)
                    continue
                this_date = datetime(self._view_year, self._view_month, day).date()
                is_selected = this_date == self._selected_date
                is_today = this_date == today
                is_past = this_date < today

                bg = c.primary if is_selected else (c.primary_soft if is_today else c.surface_alt)
                fg = c.primary_text if is_selected else (c.primary if is_today else ("#94a3b8" if is_past else c.text))
                btn = tk.Button(
                    self._cal_grid,
                    text=str(day),
                    font=self.theme.font_bold if (is_selected or is_today) else self.theme.font_body,
                    bg=bg,
                    fg=fg,
                    activebackground=c.primary_soft,
                    activeforeground=c.primary,
                    relief="solid" if is_today and not is_selected else "flat",
                    bd=1 if is_today and not is_selected else 0,
                    width=3,
                    pady=self._px(3),
                    cursor="hand2",
                    command=lambda d=day: self._select_day(d),
                )
                btn.grid(row=row_idx, column=col_idx, padx=self._px(2), pady=self._px(2))

    def _set_ampm(self, is_pm: bool) -> None:
        h12 = self._hour24 % 12
        self._hour24 = (h12 + 12) if is_pm else h12
        self._update_digital_and_summary()
        self._draw_clock()

    def _set_clock_mode(self, mode: str) -> None:
        self._commit_inline_editor()
        self._clock_mode = mode
        self._mode_hour_btn.configure(style="ChipActive.TButton" if mode == "hour" else "Ghost.TButton")
        self._mode_min_btn.configure(style="ChipActive.TButton" if mode == "minute" else "Ghost.TButton")
        self._update_digital_and_summary()
        self._draw_clock()

    def _on_digital_click(self, field: str) -> None:
        if self._inline_editor is not None:
            self._commit_inline_editor()
        self._clock_mode = field
        self._mode_hour_btn.configure(style="ChipActive.TButton" if field == "hour" else "Ghost.TButton")
        self._mode_min_btn.configure(style="ChipActive.TButton" if field == "minute" else "Ghost.TButton")
        self._draw_clock()

        parent_box = self._hour_box if field == "hour" else self._min_box
        target_lbl = self._hour_lbl if field == "hour" else self._min_lbl
        initial_val = f"{self._hour24 % 12 or 12:02d}" if field == "hour" else f"{self._minute:02d}"
        target_lbl.pack_forget()

        entry = tk.Entry(
            parent_box,
            font=self.theme.font_clock_big,
            width=2,
            justify="center",
            bg=PALETTE.surface,
            fg=PALETTE.primary,
            relief="solid",
            bd=1,
            highlightthickness=0,
        )
        entry.insert(0, initial_val)
        entry.select_range(0, "end")
        entry.pack()
        entry.focus_set()
        entry._wakeflow_field = field  # type: ignore[attr-defined]
        entry.bind("<Return>", lambda _e: self._commit_inline_editor())
        entry.bind("<FocusOut>", lambda _e: self._commit_inline_editor())
        entry.bind("<Escape>", lambda _e: self._cancel_inline_editor())
        self._inline_editor = entry

    def _commit_inline_editor(self) -> None:
        entry = self._inline_editor
        if entry is None:
            return
        self._inline_editor = None
        field = getattr(entry, "_wakeflow_field", "hour")
        raw = entry.get().strip()
        entry.destroy()

        if raw.isdigit():
            val = int(raw)
            if field == "hour":
                if 13 <= val <= 23 or val == 0:
                    self._hour24 = val
                elif 1 <= val <= 12:
                    is_pm = self._hour24 >= 12
                    self._hour24 = (0 if val == 12 else val) + (12 if is_pm else 0)
            else:
                if 0 <= val <= 59:
                    self._minute = val

        target_lbl = self._hour_lbl if field == "hour" else self._min_lbl
        target_lbl.pack()
        self._update_digital_and_summary()
        self._draw_clock()

    def _cancel_inline_editor(self) -> None:
        entry = self._inline_editor
        if entry is None:
            return
        self._inline_editor = None
        field = getattr(entry, "_wakeflow_field", "hour")
        entry.destroy()
        target_lbl = self._hour_lbl if field == "hour" else self._min_lbl
        target_lbl.pack()

    def _on_dial_pointer(self, event: tk.Event) -> None:
        self._commit_inline_editor()
        center = self._dial_size / 2.0
        dx = event.x - center
        dy = event.y - center
        if math.hypot(dx, dy) < self._px(10):
            return

        if self._clock_mode == "hour":
            h12 = clock_vector_to_hour12(dx, dy)
            is_pm = self._hour24 >= 12
            self._hour24 = (0 if h12 == 12 else h12) + (12 if is_pm else 0)
        else:
            self._minute = clock_vector_to_minute(dx, dy)

        self._update_digital_and_summary()
        self._draw_clock()

    def _on_dial_release(self, _event: tk.Event) -> None:
        # Smooth Material-style flow: after picking Hour, switch straight to Minute.
        if self._clock_mode == "hour":
            self._set_clock_mode("minute")

    def _draw_clock(self) -> None:
        c = PALETTE
        cv = self._clock_canvas
        cv.delete("all")

        size = self._dial_size
        cx = size / 2.0
        cy = size / 2.0
        r_face = size * 0.47
        r_num = size * 0.36
        r_tick_outer = size * 0.445

        # Face circle
        cv.create_oval(cx - r_face, cy - r_face, cx + r_face, cy + r_face, fill=c.surface_muted, outline=c.border, width=1)

        if self._clock_mode == "minute":
            for m in range(60):
                ang = math.radians(m * 6 - 90)
                is_major = m % 5 == 0
                r_in = r_tick_outer - (self._px(6) if is_major else self._px(3))
                cv.create_line(
                    cx + r_in * math.cos(ang),
                    cy + r_in * math.sin(ang),
                    cx + r_tick_outer * math.cos(ang),
                    cy + r_tick_outer * math.sin(ang),
                    fill=c.border_strong if is_major else "#cbd5e1",
                    width=2 if is_major else 1,
                )

        # Active hand vector
        if self._clock_mode == "hour":
            h12 = self._hour24 % 12 or 12
            sel_angle = math.radians((h12 % 12) * 30 - 90)
        else:
            sel_angle = math.radians(self._minute * 6 - 90)

        hx = cx + r_num * math.cos(sel_angle)
        hy = cy + r_num * math.sin(sel_angle)
        cv.create_line(cx, cy, hx, hy, fill=c.primary, width=self._px(2))
        knob_r = self._px(16)
        cv.create_oval(hx - knob_r, hy - knob_r, hx + knob_r, hy + knob_r, fill=c.primary, outline="")
        dot_r = self._px(4)
        cv.create_oval(cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r, fill=c.primary, outline="")

        # Dial numbers
        if self._clock_mode == "hour":
            for h in range(1, 13):
                ang = math.radians((h % 12) * 30 - 90)
                tx = cx + r_num * math.cos(ang)
                ty = cy + r_num * math.sin(ang)
                active = h == (self._hour24 % 12 or 12)
                cv.create_text(
                    tx,
                    ty,
                    text=str(h),
                    font=self.theme.font_clock_num,
                    fill=c.primary_text if active else c.text,
                )
        else:
            for m in range(0, 60, 5):
                ang = math.radians(m * 6 - 90)
                tx = cx + r_num * math.cos(ang)
                ty = cy + r_num * math.sin(ang)
                active = m == self._minute
                cv.create_text(
                    tx,
                    ty,
                    text=f"{m:02d}",
                    font=self.theme.font_clock_num,
                    fill=c.primary_text if active else c.text,
                )
            # Show exact non-multiple-of-5 minute right inside the selected knob.
            if self._minute % 5 != 0:
                cv.create_text(hx, hy, text=f"{self._minute:02d}", font=self.theme.font_clock_num, fill=c.primary_text)

    def _update_digital_and_summary(self) -> None:
        c = PALETTE
        h12 = self._hour24 % 12 or 12
        is_pm = self._hour24 >= 12
        self._hour_lbl.configure(text=f"{h12:02d}")
        self._min_lbl.configure(text=f"{self._minute:02d}")

        hour_active = self._clock_mode == "hour"
        self._hour_box.configure(bg=c.primary_soft if hour_active else c.surface_muted)
        self._hour_lbl.configure(bg=c.primary_soft if hour_active else c.surface_muted, fg=c.primary if hour_active else c.text)
        self._min_box.configure(bg=c.surface_muted if hour_active else c.primary_soft)
        self._min_lbl.configure(bg=c.surface_muted if hour_active else c.primary_soft, fg=c.text if hour_active else c.primary)

        self._am_btn.configure(bg=c.primary_soft if not is_pm else c.surface_muted, fg=c.primary if not is_pm else c.text_secondary)
        self._pm_btn.configure(bg=c.primary_soft if is_pm else c.surface_muted, fg=c.primary if is_pm else c.text_secondary)
        self._update_summary()

    def _update_summary(self) -> None:
        dt = self._current_datetime()
        rel, is_past = format_countdown(dt)
        suffix = " (in the past!)" if is_past else f" ({rel})"
        self._summary_lbl.configure(
            text=f"{format_friendly_datetime(dt)}{suffix}",
            fg=PALETTE.warning if is_past else PALETTE.text,
        )

    def _on_escape(self, _event: tk.Event) -> None:
        if self._inline_editor is not None:
            self._cancel_inline_editor()
        else:
            self.destroy()

    def _on_enter(self, _event: tk.Event) -> None:
        if self._inline_editor is not None:
            self._commit_inline_editor()
            return
        self._apply()

    def _apply(self) -> None:
        self._commit_inline_editor()
        self._sync_seconds()
        dt = self._current_datetime()
        self._on_apply(dt)
        self.destroy()


class InlineDateTimePicker(tk.Frame):
    """Click-to-type Date/Time pill + interactive Clock dialog button + live countdown + quick chips."""

    def __init__(self, master: tk.Misc, theme: Theme, initial_dt: datetime) -> None:
        super().__init__(master, bg=PALETTE.surface)
        self.theme = theme
        self._value = initial_dt.replace(microsecond=0)
        self._scheduled_value: Optional[datetime] = None
        self._editing = False
        self._entry: Optional[tk.Entry] = None
        self._dialog: Optional[DateTimePickerDialog] = None
        c = PALETTE

        # Top row: clickable pill + Pick Clock button + countdown
        row = tk.Frame(self, bg=c.surface)
        row.pack(fill="x", anchor="w")

        self._pill_frame = tk.Frame(
            row,
            bg=c.primary_soft,
            highlightbackground=c.primary,
            highlightthickness=1,
            padx=self._px(10),
            pady=self._px(6),
            cursor="xterm",
        )
        self._pill_frame.pack(side="left")

        self._display_lbl = tk.Label(
            self._pill_frame,
            text="",
            font=theme.font_datetime_pill,
            bg=c.primary_soft,
            fg=c.primary,
            cursor="xterm",
        )
        self._display_lbl.pack(side="left")
        self._display_hint = tk.Label(
            self._pill_frame,
            text="  ✎",
            font=theme.font_hint,
            bg=c.primary_soft,
            fg=c.text_muted,
            cursor="xterm",
        )
        self._display_hint.pack(side="left")

        for widget in (self._pill_frame, self._display_lbl, self._display_hint):
            widget.bind("<Button-1>", lambda _e: self._enter_edit_mode())

        ttk.Button(row, text="◷  Clock & Date", command=self.open_dialog).pack(side="left", padx=(self._px(8), 0))

        self._countdown_lbl = tk.Label(row, text="", font=theme.font_bold, bg=c.surface, fg=c.text_secondary)
        self._countdown_lbl.pack(side="left", padx=(self._px(10), 0))

        self._reset_btn = ttk.Button(
            row,
            text="Reset +5m",
            style="Ghost.TButton",
            command=lambda: self.set_relative(minutes=5),
        )
        # Packed automatically only when draft time is in the past.

        # Inline feedback line (parse errors or friendly typing hint)
        self._status_lbl = tk.Label(
            self,
            text="Click the time above to type directly (e.g. 4:20 am, tomorrow 4:15am, +90m, or 2026-12-23 04:20).",
            font=theme.font_hint,
            bg=c.surface,
            fg=c.text_muted,
            anchor="w",
        )
        self._status_lbl.pack(fill="x", pady=(self._px(4), self._px(6)))

        # Quick preset chips row
        chips = tk.Frame(self, bg=c.surface)
        chips.pack(fill="x", anchor="w")
        for label, fn in (
            ("+1m", lambda: self.set_relative(minutes=1)),
            ("+5m", lambda: self.set_relative(minutes=5)),
            ("+15m", lambda: self.set_relative(minutes=15)),
            ("+1h", lambda: self.set_relative(hours=1)),
            ("+2h", lambda: self.set_relative(hours=2)),
            ("04:20 AM", self.set_next_0420),
        ):
            ttk.Button(chips, text=label, style="Ghost.TButton", command=fn).pack(
                side="left", padx=(0, self._px(5))
            )

        self._render_display()

    def _px(self, value: int) -> int:
        return self.theme.px(value)

    def get_datetime(self) -> datetime:
        if self._editing:
            self._commit_edit()
        return self._value

    def mark_scheduled(self, dt: datetime) -> None:
        """Show confirmation right next to the picker when this time is actively scheduled."""
        self._cancel_edit()
        self._value = dt.replace(microsecond=0)
        self._scheduled_value = self._value
        self._status_lbl.configure(
            text="✓ Scheduled! Change the time or click a preset below to prepare another schedule.",
            fg=PALETTE.success,
        )
        self._render_display()

    def clear_scheduled_mark(self) -> None:
        if self._scheduled_value is not None:
            self._scheduled_value = None
            self._status_lbl.configure(
                text="Click the time above to type directly (e.g. 4:20 am, tomorrow 4:15am, +90m, or 2026-12-23 04:20).",
                fg=PALETTE.text_muted,
            )
            self._render_display()

    def set_datetime(self, dt: datetime) -> None:
        self._cancel_edit()
        self._value = dt.replace(microsecond=0)
        self._scheduled_value = None
        self._status_lbl.configure(
            text="Click the time above to type directly (e.g. 4:20 am, tomorrow 4:15am, +90m, or 2026-12-23 04:20).",
            fg=PALETTE.text_muted,
        )
        self._render_display()

    def set_relative(self, minutes: int = 0, hours: int = 0) -> None:
        self.set_datetime(datetime.now() + timedelta(minutes=minutes, hours=hours))

    def set_next_0420(self) -> None:
        now = datetime.now()
        target = now.replace(hour=4, minute=20, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        self.set_datetime(target)

    def open_dialog(self) -> None:
        self._commit_edit()
        if self._dialog is not None and self._dialog.winfo_exists():
            self._dialog.lift()
            return
        self._dialog = DateTimePickerDialog(self, self._value, self.theme, on_apply=self.set_datetime)

    def tick_countdown(self) -> None:
        rel, is_past = format_countdown(self._value)
        is_scheduled = self._scheduled_value is not None and self._value == self._scheduled_value

        if is_scheduled:
            if is_past:
                self._countdown_lbl.configure(text=f"✓ Triggered ({rel})", fg=PALETTE.text_muted)
                if not self._reset_btn.winfo_ismapped():
                    self._reset_btn.pack(side="left", padx=(self._px(6), 0))
            else:
                self._countdown_lbl.configure(text=f"✓ Scheduled ({rel})", fg=PALETTE.success)
                if self._reset_btn.winfo_ismapped():
                    self._reset_btn.pack_forget()
        elif is_past:
            self._countdown_lbl.configure(text=f"⚠ Past ({rel}) — not scheduled", fg=PALETTE.warning)
            if not self._reset_btn.winfo_ismapped():
                self._reset_btn.pack(side="left", padx=(self._px(6), 0))
        else:
            self._countdown_lbl.configure(text=f"Draft: {rel} (not scheduled yet)", fg=PALETTE.text_secondary)
            if self._reset_btn.winfo_ismapped():
                self._reset_btn.pack_forget()

    def _render_display(self) -> None:
        self._display_lbl.configure(text=format_friendly_datetime(self._value))
        self.tick_countdown()

    def _enter_edit_mode(self) -> None:
        if self._editing:
            return
        self._editing = True
        self._display_lbl.pack_forget()
        self._display_hint.pack_forget()

        entry = tk.Entry(
            self._pill_frame,
            font=self.theme.font_datetime_pill,
            width=22,
            bg=PALETTE.surface,
            fg=PALETTE.text,
            relief="flat",
            highlightthickness=0,
        )
        entry.insert(0, self._value.strftime("%Y-%m-%d %H:%M:%S"))
        entry.select_range(0, "end")
        entry.pack(side="left")
        entry.focus_set()
        entry.bind("<Return>", lambda _e: self._commit_edit())
        entry.bind("<FocusOut>", lambda _e: self._commit_edit())
        entry.bind("<Escape>", lambda _e: self._cancel_edit())
        self._entry = entry
        self._status_lbl.configure(
            text="Press Enter to apply or Esc to cancel  •  Accepts: 4:20 am, tomorrow 4:15am, +90m, YYYY-MM-DD HH:MM:SS",
            fg=PALETTE.primary,
        )

    def _commit_edit(self) -> None:
        if not self._editing or self._entry is None:
            return
        raw = self._entry.get()
        entry = self._entry
        self._entry = None
        self._editing = False
        entry.destroy()
        self._display_lbl.pack(side="left")
        self._display_hint.pack(side="left")

        try:
            parsed = parse_flexible_datetime(raw)
        except ValueError as exc:
            self._status_lbl.configure(text=str(exc), fg=PALETTE.danger)
            self._render_display()
            return

        changed = parsed != self._value
        self._value = parsed
        if changed:
            self._scheduled_value = None
            self._status_lbl.configure(
                text="Click the time above to type directly (e.g. 4:20 am, tomorrow 4:15am, +90m, or 2026-12-23 04:20).",
                fg=PALETTE.text_muted,
            )
        self._render_display()

    def _cancel_edit(self) -> None:
        if not self._editing or self._entry is None:
            return
        entry = self._entry
        self._entry = None
        self._editing = False
        entry.destroy()
        self._display_lbl.pack(side="left")
        self._display_hint.pack(side="left")
        self._render_display()
