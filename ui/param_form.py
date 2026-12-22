"""Dynamically builds DPI-aware Tkinter form inputs from any TaskAction's list[ActionParam]."""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk
from typing import Any, Callable, Optional

from core.models import ActionParam, ParamType


class ActionParamForm(ttk.Frame):
    """Auto-renders typed inputs for built-in and plugin actions with zero hardcoded UI."""

    def __init__(
        self,
        master: tk.Misc,
        dpi_scale: float = 1.0,
        body_font: Optional[tkfont.Font] = None,
        hint_font: Optional[tkfont.Font] = None,
        mono_font: Optional[tkfont.Font] = None,
    ) -> None:
        super().__init__(master)
        self._scale = max(1.0, dpi_scale)
        self._body_font = body_font
        self._hint_font = hint_font
        self._mono_font = mono_font
        self._params: list[ActionParam] = []
        self._getters: dict[str, Callable[[], Any]] = {}
        self._hint_labels: list[ttk.Label] = []
        self._wraplength = self._px(420)
        self.columnconfigure(1, weight=1)

    def _px(self, value: int) -> int:
        return max(1, int(round(value * self._scale)))

    def update_wraplength(self, width_px: int) -> None:
        self._wraplength = max(self._px(220), int(width_px))
        for lbl in self._hint_labels:
            if lbl.winfo_exists():
                lbl.configure(wraplength=self._wraplength)

    def render(self, params: list[ActionParam]) -> None:
        for child in self.winfo_children():
            child.destroy()
        self._params = list(params)
        self._getters.clear()
        self._hint_labels.clear()

        if not self._params:
            ttk.Label(self, text="This action requires no extra parameters.", foreground="#555555").grid(
                row=0, column=0, columnspan=2, sticky="w", pady=self._px(4)
            )
            return

        pad_r = self._px(10)
        pad_top = self._px(6)
        pad_bot = self._px(2)

        for row, param in enumerate(self._params):
            label_text = param.label + (" *" if param.required else "")
            ttk.Label(self, text=label_text).grid(
                row=row * 2, column=0, sticky="nw", padx=(0, pad_r), pady=(pad_top, pad_bot)
            )

            if param.param_type == ParamType.BOOL:
                var = tk.BooleanVar(value=bool(param.default))
                ttk.Checkbutton(self, variable=var).grid(row=row * 2, column=1, sticky="w", pady=(pad_top, pad_bot))
                self._getters[param.key] = lambda v=var: bool(v.get())

            elif param.param_type == ParamType.CHOICE:
                var = tk.StringVar(value=str(param.default or (param.choices[0] if param.choices else "")))
                cb = ttk.Combobox(self, textvariable=var, values=list(param.choices), state="readonly")
                cb.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                self._getters[param.key] = lambda v=var: v.get()

            elif param.param_type == ParamType.INT:
                var = tk.StringVar(value=str(param.default if param.default != "" else 0))
                frm = ttk.Spinbox(
                    self,
                    textvariable=var,
                    from_=param.min_value if param.min_value is not None else -999999,
                    to=param.max_value if param.max_value is not None else 999999,
                    width=12,
                )
                frm.grid(row=row * 2, column=1, sticky="w", pady=(pad_top, pad_bot))
                self._getters[param.key] = lambda v=var, p=param: self._parse_int(v.get(), p)

            elif param.param_type == ParamType.TEXT:
                txt = tk.Text(
                    self,
                    height=3,
                    width=36,
                    wrap="word",
                    font=self._mono_font or ("Consolas", 9),
                    padx=self._px(6),
                    pady=self._px(4),
                    relief="solid",
                    borderwidth=1,
                    highlightthickness=0,
                )
                txt.insert("1.0", str(param.default or ""))
                txt.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                self._getters[param.key] = lambda w=txt: w.get("1.0", "end-1c")

            elif param.param_type == ParamType.PATH:
                var = tk.StringVar(value=str(param.default or ""))
                row_frm = ttk.Frame(self)
                row_frm.grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                row_frm.columnconfigure(0, weight=1)
                ttk.Entry(row_frm, textvariable=var).grid(row=0, column=0, sticky="ew")
                ttk.Button(row_frm, text="Browse...", width=10, command=lambda v=var: self._browse_dir(v)).grid(
                    row=0, column=1, padx=(self._px(6), 0)
                )
                self._getters[param.key] = lambda v=var: v.get().strip()

            else:
                var = tk.StringVar(value=str(param.default or ""))
                ttk.Entry(self, textvariable=var).grid(row=row * 2, column=1, sticky="ew", pady=(pad_top, pad_bot))
                self._getters[param.key] = lambda v=var: v.get()

            if param.description:
                hint = ttk.Label(
                    self,
                    text=param.description,
                    foreground="#666666",
                    font=self._hint_font or ("Segoe UI", 8),
                    wraplength=self._wraplength,
                    justify="left",
                )
                hint.grid(row=row * 2 + 1, column=1, sticky="ew", pady=(0, self._px(2)))
                self._hint_labels.append(hint)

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
