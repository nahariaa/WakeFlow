"""Windows SetThreadExecutionState keep-awake service running on a dedicated persistent thread."""

from __future__ import annotations

import ctypes
import logging
import threading

from core.interfaces import KeepAwakeService
from platform_win.win32_defs import ES_CONTINUOUS, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED


class Win32KeepAwakeService(KeepAwakeService):
    """Holds OS sleep assertions on a single persistent daemon thread (per-thread Win32 API rule)."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger("wakeflow.keep_awake")
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
        self._kernel32.SetThreadExecutionState.restype = ctypes.c_uint32

        self._lock = threading.Lock()
        self._system_awake = False
        self._display_awake = False
        self._wakeup = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._worker, name="KeepAwakeThread", daemon=True)
        self._thread.start()

    def _compute_flags(self) -> int:
        flags = ES_CONTINUOUS
        if self._system_awake:
            flags |= ES_SYSTEM_REQUIRED
        if self._display_awake:
            flags |= ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        return flags

    def _worker(self) -> None:
        last_flags = ES_CONTINUOUS
        while not self._stop.is_set():
            with self._lock:
                flags = self._compute_flags()
            if flags != last_flags or flags != ES_CONTINUOUS:
                res = self._kernel32.SetThreadExecutionState(flags)
                if res == 0:
                    self.logger.warning("SetThreadExecutionState(0x%X) returned 0 (err=%d).", flags, ctypes.get_last_error())
                elif flags != last_flags:
                    self.logger.info("Keep-awake state updated: system=%s, display=%s", self._system_awake, self._display_awake)
                last_flags = flags
            self._wakeup.wait(timeout=30.0)
            self._wakeup.clear()

        # Clear assertion cleanly before thread exits.
        self._kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        self.logger.info("Keep-awake assertions released.")

    def set_enabled(self, system_awake: bool, display_awake: bool = False) -> None:
        with self._lock:
            self._system_awake = bool(system_awake or display_awake)
            self._display_awake = bool(display_awake)
        self._wakeup.set()

    def is_system_awake(self) -> bool:
        with self._lock:
            return self._system_awake

    def is_display_awake(self) -> bool:
        with self._lock:
            return self._display_awake

    def shutdown(self) -> None:
        self._stop.set()
        self._wakeup.set()
        self._thread.join(timeout=2.0)


class MockKeepAwakeService(KeepAwakeService):
    """Cross-platform no-op keep-awake service used for testing outside Windows."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger("wakeflow.keep_awake.mock")
        self._system_awake = False
        self._display_awake = False

    def set_enabled(self, system_awake: bool, display_awake: bool = False) -> None:
        self._system_awake = bool(system_awake or display_awake)
        self._display_awake = bool(display_awake)
        self.logger.info("[MOCK] Keep-awake: system=%s, display=%s", self._system_awake, self._display_awake)

    def is_system_awake(self) -> bool:
        return self._system_awake

    def is_display_awake(self) -> bool:
        return self._display_awake

    def shutdown(self) -> None:
        self._system_awake = False
        self._display_awake = False
