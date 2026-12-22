"""Win32 focus verification, Unicode SendInput, Clipboard paste, and hotkey sender (+ dev mock)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import time

from core.interfaces import InputController
from platform_win.win32_defs import (
    CF_UNICODETEXT,
    DESKTOP_SWITCHDESKTOP,
    EXTENDED_VKS,
    GMEM_MOVEABLE,
    INPUT,
    INPUT_KEYBOARD,
    KEYBDINPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    SW_RESTORE,
    VK_CODES,
    expected_input_struct_size,
    parse_hotkey_combo,
)


class Win32InputController(InputController):
    """Focuses target windows safely and delivers Unicode text or hotkeys via Win32 SendInput."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger("wakeflow.input")
        actual = ctypes.sizeof(INPUT)
        expected = expected_input_struct_size()
        if actual != expected:
            raise RuntimeError(f"INPUT struct size mismatch: got {actual}, expected {expected}.")

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        # Window / focus functions
        self._user32.IsWindow.argtypes = [wintypes.HWND]
        self._user32.IsWindow.restype = wintypes.BOOL
        self._user32.IsIconic.argtypes = [wintypes.HWND]
        self._user32.IsIconic.restype = wintypes.BOOL
        self._user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.ShowWindow.restype = wintypes.BOOL
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        self._user32.SetForegroundWindow.restype = wintypes.BOOL
        self._user32.BringWindowToTop.argtypes = [wintypes.HWND]
        self._user32.BringWindowToTop.restype = wintypes.BOOL
        self._user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self._user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        self._user32.AttachThreadInput.restype = wintypes.BOOL
        self._user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._user32.OpenInputDesktop.restype = ctypes.c_void_p
        self._user32.CloseDesktop.argtypes = [ctypes.c_void_p]
        self._user32.CloseDesktop.restype = wintypes.BOOL
        self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self._user32.SendInput.restype = wintypes.UINT

        # Clipboard functions (64-bit safe pointer/handle return types)
        self._user32.OpenClipboard.argtypes = [wintypes.HWND]
        self._user32.OpenClipboard.restype = wintypes.BOOL
        self._user32.CloseClipboard.argtypes = []
        self._user32.CloseClipboard.restype = wintypes.BOOL
        self._user32.EmptyClipboard.argtypes = []
        self._user32.EmptyClipboard.restype = wintypes.BOOL
        self._user32.GetClipboardData.argtypes = [wintypes.UINT]
        self._user32.GetClipboardData.restype = ctypes.c_void_p
        self._user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        self._user32.SetClipboardData.restype = ctypes.c_void_p

        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        self._kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self._kernel32.GlobalAlloc.restype = ctypes.c_void_p
        self._kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        self._kernel32.GlobalLock.restype = ctypes.c_void_p
        self._kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        self._kernel32.GlobalUnlock.restype = wintypes.BOOL
        self._kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        self._kernel32.GlobalFree.restype = ctypes.c_void_p

    def get_foreground_window(self) -> int:
        return int(self._user32.GetForegroundWindow() or 0)

    def is_workstation_locked(self) -> bool:
        hdesk = self._user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            return True
        self._user32.CloseDesktop(hdesk)
        return False

    def focus_window(self, handle: int, timeout_seconds: float = 3.0) -> bool:
        hwnd = wintypes.HWND(handle)
        if not self._user32.IsWindow(hwnd):
            return False

        deadline = time.monotonic() + max(0.5, timeout_seconds)
        cur_tid = self._kernel32.GetCurrentThreadId()

        while time.monotonic() < deadline:
            if self._user32.IsIconic(hwnd):
                self._user32.ShowWindow(hwnd, SW_RESTORE)
                time.sleep(0.15)

            fg_hwnd = self._user32.GetForegroundWindow()
            if int(fg_hwnd or 0) == handle:
                return True

            fg_tid = self._user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            target_tid = self._user32.GetWindowThreadProcessId(hwnd, None)

            attached_fg = False
            attached_target = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(self._user32.AttachThreadInput(cur_tid, fg_tid, True))
                if target_tid and target_tid != cur_tid:
                    attached_target = bool(self._user32.AttachThreadInput(cur_tid, target_tid, True))
                self._user32.BringWindowToTop(hwnd)
                self._user32.SetForegroundWindow(hwnd)
            finally:
                if attached_target:
                    self._user32.AttachThreadInput(cur_tid, target_tid, False)
                if attached_fg:
                    self._user32.AttachThreadInput(cur_tid, fg_tid, False)

            time.sleep(0.15)
            if self.get_foreground_window() == handle:
                return True

        return self.get_foreground_window() == handle

    def _send_inputs(self, items: list[INPUT]) -> None:
        if not items:
            return
        arr = (INPUT * len(items))(*items)
        sent = self._user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
        if sent != len(items):
            err = ctypes.get_last_error()
            raise RuntimeError(f"SendInput sent {sent}/{len(items)} events (Win32 error {err}).")

    def _vk_event(self, vk: int, key_up: bool = False) -> INPUT:
        flags = 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= KEYEVENTF_KEYUP
        return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0))

    def _unicode_event(self, code_unit: int, key_up: bool = False) -> INPUT:
        flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
        return INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0))

    def send_unicode_text(self, text: str, delay_ms: int = 0) -> None:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        for ch in normalized:
            if ch == "\n":
                vk_enter = VK_CODES["enter"]
                self._send_inputs([self._vk_event(vk_enter, False), self._vk_event(vk_enter, True)])
            else:
                # UTF-16LE handles surrogate pairs for emoji and non-BMP characters cleanly.
                raw = ch.encode("utf-16-le")
                events: list[INPUT] = []
                for idx in range(0, len(raw), 2):
                    unit = int.from_bytes(raw[idx : idx + 2], "little")
                    events.append(self._unicode_event(unit, False))
                    events.append(self._unicode_event(unit, True))
                self._send_inputs(events)
            if delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

    def _open_clipboard_retry(self, retries: int = 10) -> None:
        for _ in range(retries):
            if self._user32.OpenClipboard(None):
                return
            time.sleep(0.05)
        raise RuntimeError("Could not open Windows clipboard (locked by another application).")

    def _read_clipboard_text(self) -> str | None:
        self._open_clipboard_retry()
        try:
            handle = self._user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = self._kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                self._kernel32.GlobalUnlock(handle)
        finally:
            self._user32.CloseClipboard()

    def _write_clipboard_text(self, text: str) -> None:
        data = (text + "\0").encode("utf-16-le")
        self._open_clipboard_retry()
        try:
            self._user32.EmptyClipboard()
            hmem = self._kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not hmem:
                raise MemoryError("GlobalAlloc failed while preparing clipboard text.")
            ptr = self._kernel32.GlobalLock(hmem)
            if not ptr:
                self._kernel32.GlobalFree(hmem)
                raise MemoryError("GlobalLock failed while preparing clipboard text.")
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                self._kernel32.GlobalUnlock(hmem)
            if not self._user32.SetClipboardData(CF_UNICODETEXT, hmem):
                self._kernel32.GlobalFree(hmem)
                raise RuntimeError(f"SetClipboardData failed (Win32 error {ctypes.get_last_error()}).")
        finally:
            self._user32.CloseClipboard()

    def paste_text(self, text: str, shortcut: str = "ctrl+v", restore_clipboard: bool = True) -> None:
        previous = None
        if restore_clipboard:
            try:
                previous = self._read_clipboard_text()
            except Exception:
                previous = None

        self._write_clipboard_text(text)
        time.sleep(0.05)
        self.send_hotkey(shortcut)
        time.sleep(0.15)

        if restore_clipboard and previous is not None:
            try:
                self._write_clipboard_text(previous)
            except Exception:
                self.logger.warning("Could not restore previous clipboard text after paste.")

    def send_hotkey(self, combo: str) -> None:
        vks = parse_hotkey_combo(combo)
        events = [self._vk_event(vk, key_up=False) for vk in vks]
        events.extend(self._vk_event(vk, key_up=True) for vk in reversed(vks))
        self._send_inputs(events)


class MockInputController(InputController):
    """Records input operations in memory for tests and non-Windows dev runs."""

    def __init__(self, locked: bool = False) -> None:
        self.locked = locked
        self.foreground = 0
        self.events: list[tuple[str, object]] = []

    def focus_window(self, handle: int, timeout_seconds: float = 3.0) -> bool:
        if self.locked:
            return False
        self.foreground = handle
        self.events.append(("focus", handle))
        return True

    def get_foreground_window(self) -> int:
        return self.foreground

    def is_workstation_locked(self) -> bool:
        return self.locked

    def send_unicode_text(self, text: str, delay_ms: int = 0) -> None:
        self.events.append(("unicode", text))

    def paste_text(self, text: str, shortcut: str = "ctrl+v", restore_clipboard: bool = True) -> None:
        self.events.append(("paste", (text, shortcut, restore_clipboard)))

    def send_hotkey(self, combo: str) -> None:
        self.events.append(("hotkey", combo))
