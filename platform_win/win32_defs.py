"""Exact Win32 structures, constants, and virtual-key maps (safe on both 32-bit and 64-bit Python)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

# SetThreadExecutionState flags
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

# Window styles & commands
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
SW_RESTORE = 9
DWMWA_CLOAKED = 14

# Process access & elevation inspection
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

# SendInput constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MAPVK_VK_TO_VSC = 0
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

# Clipboard constants
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

# Desktop / lock check
DESKTOP_SWITCHDESKTOP = 0x0100

# Pointer-sized unsigned int (ULONG_PTR)
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("_u", _INPUT_UNION),
    ]


# Common virtual-key codes (WinUser.h)
VK_CODES: dict[str, int] = {
    "backspace": 0x08,
    "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "super": 0x5B,
}

# Add F1..F12
for _i in range(1, 13):
    VK_CODES[f"f{_i}"] = 0x6F + _i

EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B}


def parse_hotkey_combo(combo: str) -> list[int]:
    """Parse combos like 'ctrl+v', 'shift+insert', 'alt+f4', '{ENTER}', or 'a' into VK codes."""
    raw = combo.strip().lower()
    if raw.startswith("{") and raw.endswith("}"):
        raw = raw[1:-1].strip()
    if not raw:
        raise ValueError("Hotkey combo cannot be empty.")

    tokens = [tok.strip() for tok in raw.split("+") if tok.strip()]
    if not tokens:
        raise ValueError(f"Invalid hotkey combo: {combo!r}")

    vks: list[int] = []
    for tok in tokens:
        if tok in VK_CODES:
            vks.append(VK_CODES[tok])
        elif len(tok) == 1 and "a" <= tok <= "z":
            vks.append(ord(tok.upper()))
        elif len(tok) == 1 and "0" <= tok <= "9":
            vks.append(ord(tok))
        else:
            raise ValueError(f"Unsupported key token '{tok}' in combo {combo!r}.")
    return vks


def enable_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness (v2 when available) on Windows for crisp UI rendering."""
    # Try Per-Monitor v2 first (Windows 10 1703+)
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4 & ((1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1))):
                return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_dpi_scale(hwnd: int = 0) -> float:
    """Return active Windows display DPI scale factor (1.0=96 DPI, 1.25=120, 1.5=144, etc.)."""
    import sys

    if sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            if hwnd and hasattr(user32, "GetDpiForWindow"):
                user32.GetDpiForWindow.argtypes = [wintypes.HWND]
                user32.GetDpiForWindow.restype = wintypes.UINT
                dpi = int(user32.GetDpiForWindow(wintypes.HWND(hwnd)))
                if dpi > 0:
                    return max(1.0, dpi / 96.0)
            if hasattr(user32, "GetDpiForSystem"):
                user32.GetDpiForSystem.argtypes = []
                user32.GetDpiForSystem.restype = wintypes.UINT
                dpi = int(user32.GetDpiForSystem())
                if dpi > 0:
                    return max(1.0, dpi / 96.0)
        except Exception:
            pass
    return 1.0


def expected_input_struct_size() -> int:
    """Return expected sizeof(INPUT) for the active pointer width (40B x64, 28B x86)."""
    return 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28


# Ensure wintypes referenced cleanly across modules
__all__ = [
    "wintypes",
    "INPUT",
    "KEYBDINPUT",
    "MOUSEINPUT",
    "HARDWAREINPUT",
    "ES_CONTINUOUS",
    "ES_SYSTEM_REQUIRED",
    "ES_DISPLAY_REQUIRED",
    "GWL_EXSTYLE",
    "WS_EX_TOOLWINDOW",
    "WS_EX_APPWINDOW",
    "SW_RESTORE",
    "DWMWA_CLOAKED",
    "PROCESS_QUERY_LIMITED_INFORMATION",
    "TOKEN_QUERY",
    "TOKEN_ELEVATION_CLASS",
    "MAPVK_VK_TO_VSC",
    "INPUT_KEYBOARD",
    "KEYEVENTF_EXTENDEDKEY",
    "KEYEVENTF_KEYUP",
    "KEYEVENTF_UNICODE",
    "CF_UNICODETEXT",
    "GMEM_MOVEABLE",
    "DESKTOP_SWITCHDESKTOP",
    "VK_CODES",
    "EXTENDED_VKS",
    "parse_hotkey_combo",
    "enable_dpi_awareness",
    "get_dpi_scale",
    "expected_input_struct_size",
]
