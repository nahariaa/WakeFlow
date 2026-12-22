"""Cohesive modern light palette, DPI scaling helpers, and ttk styling for WakeFlow."""

from __future__ import annotations

from dataclasses import dataclass
import tkinter as tk
from tkinter import font as tkfont, ttk


@dataclass(frozen=True)
class Palette:
    bg: str = "#f3f5f8"
    surface: str = "#ffffff"
    surface_alt: str = "#f8fafc"
    surface_muted: str = "#eef2f6"
    border: str = "#d8e0ea"
    border_strong: str = "#b6c2d2"

    text: str = "#0f172a"
    text_secondary: str = "#475569"
    text_muted: str = "#64748b"

    primary: str = "#2563eb"
    primary_hover: str = "#1d4ed8"
    primary_soft: str = "#eff6ff"
    primary_text: str = "#ffffff"

    success: str = "#15803d"
    success_soft: str = "#ecfdf3"
    warning: str = "#b45309"
    warning_soft: str = "#fffbeb"
    danger: str = "#b91c1c"
    danger_soft: str = "#fef2f2"
    info: str = "#1d4ed8"
    info_soft: str = "#eff6ff"


PALETTE = Palette()


def fixed_ttk_map(style: ttk.Style, widget_style: str, option: str) -> list[tuple[str, ...]]:
    """Preserve Treeview tag colors on Tk 8.6.9+ themes."""
    return [
        entry
        for entry in style.map(widget_style, query_opt=option)
        if entry[:2] != ("!disabled", "!selected")
    ]


class Theme:
    """Holds DPI-scaled pixels, named fonts, and ttk style definitions."""

    def __init__(self, root: tk.Tk, dpi_scale: float, is_windows: bool) -> None:
        self.root = root
        self.scale = max(1.0, float(dpi_scale))
        self.is_windows = is_windows
        self.colors = PALETTE

        default_family = tkfont.nametofont("TkDefaultFont").cget("family")
        ui_family = "Segoe UI" if is_windows else default_family
        mono_family = "Consolas" if is_windows else "DejaVu Sans Mono"

        self.font_title = tkfont.Font(root=root, family=ui_family, size=13, weight="bold")
        self.font_section = tkfont.Font(root=root, family=ui_family, size=10, weight="bold")
        self.font_body = tkfont.Font(root=root, family=ui_family, size=9)
        self.font_bold = tkfont.Font(root=root, family=ui_family, size=9, weight="bold")
        self.font_hint = tkfont.Font(root=root, family=ui_family, size=8)
        self.font_chip = tkfont.Font(root=root, family=ui_family, size=8, weight="bold")
        self.font_clock_big = tkfont.Font(root=root, family=ui_family, size=24, weight="bold")
        self.font_clock_num = tkfont.Font(root=root, family=ui_family, size=9, weight="bold")
        self.font_datetime_pill = tkfont.Font(root=root, family=ui_family, size=10, weight="bold")
        self.font_mono = tkfont.Font(root=root, family=mono_family, size=9)

        linespace = int(self.font_body.metrics("linespace"))
        self.tree_rowheight = max(linespace + self.px(12), self.px(30))

        self.apply()

    def px(self, value: int) -> int:
        return max(1, int(round(value * self.scale)))

    def apply(self) -> None:
        c = self.colors
        self.root.configure(bg=c.bg)
        style = ttk.Style(self.root)
        # 'clam' supports consistent flat modern colors & borders across Windows and Linux.
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure(".", font=self.font_body, background=c.bg, foreground=c.text)
        style.configure("TFrame", background=c.bg)
        style.configure("Card.TFrame", background=c.surface)
        style.configure("Header.TFrame", background=c.surface)
        style.configure("Muted.TFrame", background=c.surface_alt)

        style.configure("TLabel", background=c.bg, foreground=c.text)
        style.configure("Card.TLabel", background=c.surface, foreground=c.text)
        style.configure("CardMuted.TLabel", background=c.surface, foreground=c.text_muted, font=self.font_hint)
        style.configure("CardSecondary.TLabel", background=c.surface, foreground=c.text_secondary)
        style.configure("CardBold.TLabel", background=c.surface, foreground=c.text, font=self.font_bold)
        style.configure("HeaderBrand.TLabel", background=c.surface, foreground=c.text, font=self.font_title)
        style.configure("StepBadge.TLabel", background=c.primary_soft, foreground=c.primary, font=self.font_chip, padding=(self.px(7), self.px(2)))
        style.configure("SectionTitle.TLabel", background=c.surface, foreground=c.text, font=self.font_section)

        style.configure("TCheckbutton", background=c.surface, foreground=c.text, focuscolor=c.primary_soft)
        style.map("TCheckbutton", background=[("active", c.surface)])
        style.configure("Bg.TCheckbutton", background=c.bg, foreground=c.text)
        style.map("Bg.TCheckbutton", background=[("active", c.bg)])

        style.configure(
            "TEntry",
            fieldbackground=c.surface,
            foreground=c.text,
            bordercolor=c.border_strong,
            lightcolor=c.border,
            darkcolor=c.border,
            padding=(self.px(6), self.px(4)),
        )
        style.map("TEntry", bordercolor=[("focus", c.primary)])

        style.configure(
            "TCombobox",
            fieldbackground=c.surface,
            background=c.surface_muted,
            foreground=c.text,
            bordercolor=c.border_strong,
            arrowcolor=c.text_secondary,
            padding=(self.px(6), self.px(4)),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", c.surface)],
            bordercolor=[("focus", c.primary)],
        )

        style.configure(
            "TSpinbox",
            fieldbackground=c.surface,
            background=c.surface_muted,
            foreground=c.text,
            bordercolor=c.border_strong,
            arrowcolor=c.text_secondary,
            padding=(self.px(5), self.px(3)),
        )

        style.configure(
            "TButton",
            background=c.surface,
            foreground=c.text,
            bordercolor=c.border_strong,
            lightcolor=c.surface,
            darkcolor=c.surface,
            padding=(self.px(10), self.px(5)),
            focusthickness=1,
            focuscolor=c.primary,
        )
        style.map(
            "TButton",
            background=[("pressed", c.surface_muted), ("active", c.surface_alt)],
            bordercolor=[("active", c.primary)],
        )

        style.configure(
            "Primary.TButton",
            background=c.primary,
            foreground=c.primary_text,
            bordercolor=c.primary,
            lightcolor=c.primary,
            darkcolor=c.primary,
            font=self.font_bold,
            padding=(self.px(14), self.px(6)),
        )
        style.map(
            "Primary.TButton",
            background=[("pressed", "#1e40af"), ("active", c.primary_hover)],
            bordercolor=[("active", c.primary_hover)],
            foreground=[("disabled", "#cbd5e1")],
        )

        style.configure(
            "Ghost.TButton",
            background=c.surface_muted,
            foreground=c.text_secondary,
            bordercolor=c.border,
            lightcolor=c.surface_muted,
            darkcolor=c.surface_muted,
            font=self.font_chip,
            padding=(self.px(8), self.px(4)),
        )
        style.map(
            "Ghost.TButton",
            background=[("pressed", c.border), ("active", c.primary_soft)],
            foreground=[("active", c.primary)],
            bordercolor=[("active", c.primary)],
        )

        style.configure(
            "ChipActive.TButton",
            background=c.primary_soft,
            foreground=c.primary,
            bordercolor=c.primary,
            lightcolor=c.primary_soft,
            darkcolor=c.primary_soft,
            font=self.font_chip,
            padding=(self.px(9), self.px(4)),
        )

        style.configure(
            "TNotebook",
            background=c.bg,
            borderwidth=0,
            tabmargins=(0, 0, 0, 0),
        )
        style.configure(
            "TNotebook.Tab",
            background=c.surface_muted,
            foreground=c.text_secondary,
            font=self.font_bold,
            padding=(self.px(14), self.px(8)),
            bordercolor=c.border,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", c.surface), ("active", "#e2e8f0")],
            foreground=[("selected", c.primary), ("active", c.text)],
        )

        style.configure(
            "TPanedwindow",
            background=c.bg,
        )
        style.configure(
            "Treeview",
            font=self.font_body,
            rowheight=self.tree_rowheight,
            background=c.surface,
            fieldbackground=c.surface,
            foreground=c.text,
            bordercolor=c.border,
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading",
            font=self.font_bold,
            background=c.surface_alt,
            foreground=c.text_secondary,
            bordercolor=c.border,
            relief="flat",
            padding=(self.px(8), self.px(6)),
        )
        style.map(
            "Treeview.Heading",
            background=[("active", c.surface_muted)],
        )
        style.map(
            "Treeview",
            background=[("selected", c.primary_soft)] + fixed_ttk_map(style, "Treeview", "background"),
            foreground=[("selected", c.primary)] + fixed_ttk_map(style, "Treeview", "foreground"),
        )

        style.configure(
            "Vertical.TScrollbar",
            background=c.surface_muted,
            troughcolor=c.surface_alt,
            bordercolor=c.surface_alt,
            arrowcolor=c.text_muted,
        )
        style.configure(
            "Horizontal.TScrollbar",
            background=c.surface_muted,
            troughcolor=c.surface_alt,
            bordercolor=c.surface_alt,
            arrowcolor=c.text_muted,
        )
