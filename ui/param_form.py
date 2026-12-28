"""Dynamically builds DPI-aware, context-sensitive form inputs from list[ActionParam]."""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any, Callable, Optional

from core.models import ActionParam, ParamType
from ui.theme import PALETTE, Theme


class ActionParamForm(ttk.Frame):
    """Auto-renders typed inputs with choice_labels, visible_when reactivity, and value presets."""

    def __init__(
        self,
        master: tk.Misc,
        theme: Theme,
        on_change: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame")
        self.theme = theme
        self._on_change = on_change
        self._params: list[ActionParam] = []
        self._getters: dict[str, Callable[[], Any]] = {}
        self._setters: dict[str, Callable[[Any], None]] = {}
        self._rows: dict[str, list[tk.Widget]] = {}
        self._hint_labels: list[ttk.Label] = []
        self._wraplength = self._px(420)
        self._suppress_notify = False
        self.columnconfigure(1, weight=1)

    def _px(self, value: int) -> int:
        return self.theme.px(value)

    def update_wraplength(self, width_px: int) -> None:
        self._wraplength = max(self._px(220), int(width_px))
        for lbl in self._hint_labels:
            if lbl.winfo_exists():
                lbl.configure(wraplength=self._wraplength)

    def render(self, params: list[ActionParam], initial_values: Optional[dict[str, Any]] = None) -> None:
        self._suppress_notify = True
        try:
            for child in self.winfo_children():
                child.destroy()
            self._params = list(params)
            self._getters.clear()
            self._setters.clear()
            self._rows.clear()
            self._hint_labels.clear()

            if not self._params:
                ttk.Label(
                    self,
                    text="This action requires no extra settings.",
                    style="CardMuted.TLabel",
                ).grid(row=0, column=0, columnspan=2, sticky="w", pady=self._px(4))
                return

            pad_r = self._px(12)
            pad_top = self._px(7)
            pad_bot = self._px(2)
            values_seed = dict(initial_values or {})
            c = PALETTE

            for row, param in enumerate(self._params):
                row_widgets: list[tk.Widget] = []
                label_text = param.label + (" *" if param.required else "")
                lbl = ttk.Label(self, text=label_text, style="Card.TLabel")
                lbl.grid(row=row * 2, column=0, sticky="nw", padx=(0, pad_r), pady=(pad_top, pad_bot))
                row_widgets.append(lbl)

                seed = values_seed.get(param.key, param.default)

                if param.param_type == ParamType.BOOL:
                    var = tk.BooleanVar(value=bool(seed))
                    cb = ttk.Checkbutton(self, variable=var, command=self._handle_value_changed)
                    cb.grid(row=row * 2, column=1, sticky="w", pady=(pad_top, pad_bot))
                    row_widgets.append(cb)
                    self._getters[param.key] = lambda v=var: bool(v.get())
                    self._setters[param.key] = lambda val, v=var: v.set(bool(val))

                elif param.param_type == ParamType.CHOICE:
                    label_to_value = {param.label_for_choice(ch): ch for ch in param.choices}
                    value_to_label = {ch: param.label_for_choice(ch) for ch in param.choices}
                    display_choices = [param.label_for_choice(ch) for ch in param.choices]
                    default_raw = str(seed if seed in param.choices else (param.choices[0] if param.choices else ""))
                    var = tk.StringVar(value=value_to_label.get(default_raw, default_raw))
                    combo = ttk.Combobox(self, textvariable=var, values=display_choices, state="readonly")
                    combo.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                    combo.bind("<<ComboboxSelected>>", lambda _e: self._handle_value_changed())
                    row_widgets.append(combo)
                    self._getters[param.key] = lambda v=var, m=label_to_value: m.get(v.get(), v.get())
                    self._setters[param.key] = lambda val, v=var, m=value_to_label: v.set(m.get(str(val), str(val)))

                elif param.param_type == ParamType.INT:
                    var = tk.StringVar(value=str(seed if seed != "" else 0))
                    spin = ttk.Spinbox(
                        self,
                        textvariable=var,
                        from_=param.min_value if param.min_value is not None else -999999,
                        to=param.max_value if param.max_value is not None else 999999,
                        width=12,
                    )
                    spin.grid(row=row * 2, column=1, sticky="w", pady=(pad_top, pad_bot))
                    row_widgets.append(spin)
                    self._getters[param.key] = lambda v=var, p=param: self._parse_int(v.get(), p)
                    self._setters[param.key] = lambda val, v=var: v.set(str(val))

                elif param.param_type == ParamType.TEXT:
                    txt = tk.Text(
                        self,
                        height=3,
                        width=36,
                        wrap="word",
                        font=self.theme.font_mono,
                        bg=c.surface,
                        fg=c.text,
                        insertbackground=c.primary,
                        padx=self._px(8),
                        pady=self._px(6),
                        relief="solid",
                        borderwidth=1,
                        highlightthickness=1,
                        highlightbackground=c.border_strong,
                        highlightcolor=c.primary,
                    )
                    txt.insert("1.0", str(seed or ""))
                    txt.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                    row_widgets.append(txt)
                    self._getters[param.key] = lambda w=txt: w.get("1.0", "end-1c")
                    self._setters[param.key] = lambda val, w=txt: (w.delete("1.0", "end"), w.insert("1.0", str(val or "")))

                elif param.param_type == ParamType.PATH:
                    var = tk.StringVar(value=str(seed or ""))
                    row_frm = ttk.Frame(self, style="Card.TFrame")
                    row_frm.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                    row_frm.columnconfigure(0, weight=1)
                    ttk.Entry(row_frm, textvariable=var).grid(row=0, column=0, sticky="ew")
                    ttk.Button(
                        row_frm,
                        text="Browse…",
                        style="Ghost.TButton",
                        command=lambda v=var: self._browse_dir(v),
                    ).grid(row=0, column=1, padx=(self._px(6), 0))
                    row_widgets.append(row_frm)
                    self._getters[param.key] = lambda v=var: v.get().strip()
                    self._setters[param.key] = lambda val, v=var: v.set(str(val or ""))

                else:
                    var = tk.StringVar(value=str(seed or ""))
                    ent = ttk.Entry(self, textvariable=var)
                    ent.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                    row_widgets.append(ent)
                    self._getters[param.key] = lambda v=var: v.get()
                    self._setters[param.key] = lambda val, v=var: v.set(str(val or ""))

                if param.description:
                    hint = ttk.Label(
                        self,
                        text=param.description,
                        style="CardMuted.TLabel",
                        wraplength=self._wraplength,
                        justify="left",
                    )
                    hint.grid(row=row * 2 + 1, column=1, sticky="ew", pady=(0, self._px(2)))
                    self._hint_labels.append(hint)
                    row_widgets.append(hint)

                self._rows[param.key] = row_widgets

            self._apply_visibility()
        finally:
            self._suppress_notify = False

    def current_values(self) -> dict[str, Any]:
        """Return best-effort current form values without raising on partial user input."""
        return self._safe_current_values()

    def _safe_current_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for param in self._params:
            try:
                values[param.key] = self._getters[param.key]()
            except Exception:
                values[param.key] = param.default
        return values

    def _apply_visibility(self) -> None:
        current = self._safe_current_values()
        for param in self._params:
            visible = param.is_visible_for(current)
            for widget in self._rows.get(param.key, ()):
                if visible:
                    widget.grid()
                else:
                    widget.grid_remove()

    def _handle_value_changed(self) -> None:
        if self._suppress_notify:
            return
        self._apply_visibility()
        if self._on_change is not None:
            self._on_change(self._safe_current_values())

    def set_values(self, values: dict[str, Any]) -> None:
        self._suppress_notify = True
        try:
            for key, val in values.items():
                setter = self._setters.get(key)
                if setter is not None:
                    setter(val)
            self._apply_visibility()
        finally:
            self._suppress_notify = False

    @staticmethod
    def _browse_dir(var: tk.StringVar) -> None:
        chosen = filedialog.askdirectory(initialdir=var.get() or None)
        if chosen:
            var.set(chosen)

    @staticmethod
    def _parse_int(raw: str, param: ActionParam) -> int:
        try:
            val = int(str(raw).strip())
        except ValueError as exc:
            raise ValueError(f"'{param.label}' must be an integer.") from exc
        if param.min_value is not None and val < param.min_value:
            raise ValueError(f"'{param.label}' must be >= {param.min_value}.")
        if param.max_value is not None and val > param.max_value:
            raise ValueError(f"'{param.label}' must be <= {param.max_value}.")
        return val

    def collect_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for param in self._params:
            values[param.key] = self._getters[param.key]()
        return values
