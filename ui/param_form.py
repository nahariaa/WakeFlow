"""Dynamically builds Tkinter form inputs from any TaskAction's list[ActionParam]."""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any

from core.models import ActionParam, ParamType


class ActionParamForm(ttk.Frame):
    """Auto-renders typed inputs for built-in and plugin actions with zero hardcoded UI."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master)
        self._params: list[ActionParam] = []
        self._getters: dict[str, Any] = {}
        self.columnconfigure(1, weight=1)

    def render(self, params: list[ActionParam]) -> None:
        for child in self.winfo_children():
            child.destroy()
        self._params = list(params)
        self._getters.clear()

        if not self._params:
            ttk.Label(self, text="This action requires no extra parameters.", foreground="#555555").grid(
                row=0, column=0, columnspan=2, sticky="w", pady=4
            )
            return

        for row, param in enumerate(self._params):
            label_text = param.label + (" *" if param.required else "")
            ttk.Label(self, text=label_text).grid(row=row * 2, column=0, sticky="nw", padx=(0, 8), pady=(6, 2))

            if param.param_type == ParamType.BOOL:
                var = tk.BooleanVar(value=bool(param.default))
                ttk.Checkbutton(self, variable=var).grid(row=row * 2, column=1, sticky="w", pady=(6, 2))
                self._getters[param.key] = lambda v=var: bool(v.get())

            elif param.param_type == ParamType.CHOICE:
                var = tk.StringVar(value=str(param.default or (param.choices[0] if param.choices else "")))
                cb = ttk.Combobox(self, textvariable=var, values=list(param.choices), state="readonly")
                cb.grid(row=row * 2, column=1, sticky="ew", pady=(6, 2))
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
                frm.grid(row=row * 2, column=1, sticky="w", pady=(6, 2))
                self._getters[param.key] = lambda v=var, p=param: self._parse_int(v.get(), p)

            elif param.param_type == ParamType.TEXT:
                txt = tk.Text(self, height=4, width=36, wrap="word", font=("Consolas", 9))
                txt.insert("1.0", str(param.default or ""))
                txt.grid(row=row * 2, column=1, sticky="ew", pady=(6, 2))
                self._getters[param.key] = lambda w=txt: w.get("1.0", "end-1c")

            elif param.param_type == ParamType.PATH:
                var = tk.StringVar(value=str(param.default or ""))
                row_frm = ttk.Frame(self)
                row_frm.grid(row=row * 2, column=1, sticky="ew", pady=(6, 2))
                row_frm.columnconfigure(0, weight=1)
                ttk.Entry(row_frm, textvariable=var).grid(row=0, column=0, sticky="ew")
                ttk.Button(row_frm, text="Browse...", width=9, command=lambda v=var: self._browse_dir(v)).grid(
                    row=0, column=1, padx=(6, 0)
                )
                self._getters[param.key] = lambda v=var: v.get().strip()

            else:
                var = tk.StringVar(value=str(param.default or ""))
                ttk.Entry(self, textvariable=var).grid(row=row * 2, column=1, sticky="ew", pady=(6, 2))
                self._getters[param.key] = lambda v=var: v.get()

            if param.description:
                ttk.Label(
                    self,
                    text=param.description,
                    foreground="#666666",
                    font=("Segoe UI", 8),
                    wraplength=360,
                    justify="left",
                ).grid(row=row * 2 + 1, column=1, sticky="w", pady=(0, 2))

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
