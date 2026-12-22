"""Windows EnumWindows provider with DWM cloaked filtering, process metadata, and dev mock."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path

from core.interfaces import WindowProvider
from core.models import WindowInfo
from platform_win.win32_defs import (
    DWMWA_CLOAKED,
    GWL_EXSTYLE,
    PROCESS_QUERY_LIMITED_INFORMATION,
    WS_EX_APPWINDOW,
    WS_EX_TOOLWINDOW,
)


class Win32WindowProvider(WindowProvider):
    """Enumerates real visible top-level windows matching the Windows taskbar/Alt+Tab list."""

    provider_id = "win32"
    display_name = "Windows Open Applications"

    def __init__(self, exclude_self: bool = True) -> None:
        self.exclude_self = exclude_self
        self._self_pid = os.getpid()

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            self._dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_int32
        except Exception:
            self._dwmapi = None

        self._enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        self._user32.EnumWindows.argtypes = [self._enum_proc_type, wintypes.LPARAM]
        self._user32.EnumWindows.restype = wintypes.BOOL
        self._user32.IsWindow.argtypes = [wintypes.HWND]
        self._user32.IsWindow.restype = wintypes.BOOL
        self._user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self._user32.IsWindowVisible.restype = wintypes.BOOL
        self._user32.IsIconic.argtypes = [wintypes.HWND]
        self._user32.IsIconic.restype = wintypes.BOOL
        self._user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self._user32.GetWindowTextLengthW.restype = ctypes.c_int
        self._user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self._user32.GetWindowTextW.restype = ctypes.c_int
        self._user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self._user32.GetClassNameW.restype = ctypes.c_int
        self._user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self._user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.GetWindowLongW.restype = ctypes.c_int32
        self._user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self._user32.GetWindowRect.restype = wintypes.BOOL

        self._kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    def is_valid(self, handle: int) -> bool:
        if not handle:
            return False
        return bool(self._user32.IsWindow(wintypes.HWND(handle)))

    def _is_cloaked(self, hwnd: int) -> bool:
        if self._dwmapi is None:
            return False
        cloaked = wintypes.DWORD(0)
        hr = self._dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0

    def _has_visible_size(self, hwnd: int) -> bool:
        rect = wintypes.RECT()
        if not self._user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return True
        return (rect.right - rect.left) > 0 and (rect.bottom - rect.top) > 0

    def _get_process_info(self, pid: int) -> tuple[str, str]:
        if pid <= 0:
            return "unknown", ""
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return f"pid:{pid}", ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                exe_path = buf.value
                return Path(exe_path).name, exe_path
            return f"pid:{pid}", ""
        finally:
            self._kernel32.CloseHandle(handle)

    def _get_window_title(self, hwnd: int) -> str:
        length = self._user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
        return buf.value.strip()

    def _get_class_name(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
        return buf.value.strip()

    def list_windows(self, include_hidden: bool = False) -> list[WindowInfo]:
        windows: list[WindowInfo] = []

        def callback(hwnd_val: int, _lparam: int) -> bool:
            hwnd = int(hwnd_val or 0)
            if not hwnd:
                return True
            is_min = bool(self._user32.IsIconic(wintypes.HWND(hwnd)))
            if not include_hidden:
                if not self._user32.IsWindowVisible(wintypes.HWND(hwnd)):
                    return True
                if self._is_cloaked(hwnd):
                    return True
                ex_style = self._user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
                if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
                    return True
                if not is_min and not self._has_visible_size(hwnd):
                    return True

            title = self._get_window_title(hwnd)
            if not title:
                return True

            pid_dword = wintypes.DWORD(0)
            self._user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid_dword))
            pid = int(pid_dword.value)
            if self.exclude_self and pid == self._self_pid:
                return True

            proc_name, exe_path = self._get_process_info(pid)
            class_name = self._get_class_name(hwnd)

            windows.append(
                WindowInfo(
                    handle=hwnd,
                    title=title,
                    process_id=pid,
                    process_name=proc_name,
                    executable_path=exe_path,
                    class_name=class_name,
                    is_minimized=is_min,
                    provider=self.provider_id,
                )
            )
            return True

        proc = self._enum_proc_type(callback)
        self._user32.EnumWindows(proc, 0)
        windows.sort(key=lambda w: (w.process_name.lower(), w.title.lower()))
        return windows


class MockWindowProvider(WindowProvider):
    """Provides sample windows so UI and tests can run outside Windows."""

    provider_id = "mock"
    display_name = "Mock Windows (Dev Mode)"

    def __init__(self, windows: list[WindowInfo] | None = None) -> None:
        self._windows = windows or [
            WindowInfo(
                handle=1001,
                title="Windows PowerShell - codex",
                process_id=4120,
                process_name="WindowsTerminal.exe",
                class_name="CASCADIA_HOSTING_WINDOW_CLASS",
                provider=self.provider_id,
            ),
            WindowInfo(
                handle=1002,
                title="OpenAI Docs - Google Chrome",
                process_id=6234,
                process_name="chrome.exe",
                class_name="Chrome_WidgetWin_1",
                provider=self.provider_id,
            ),
            WindowInfo(
                handle=1003,
                title="notes.txt - Notepad",
                process_id=5180,
                process_name="notepad.exe",
                class_name="Notepad",
                is_minimized=True,
                provider=self.provider_id,
            ),
        ]

    def list_windows(self, include_hidden: bool = False) -> list[WindowInfo]:
        return list(self._windows)

    def is_valid(self, handle: int) -> bool:
        return any(w.handle == handle for w in self._windows)
