"""Platform factory selecting Win32 backends on Windows and safe mocks elsewhere."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass

from core.interfaces import InputController, KeepAwakeService, WindowProvider
from core.registry import CompositeWindowProvider
from platform_win.input_controller import MockInputController, Win32InputController
from platform_win.keep_awake import MockKeepAwakeService, Win32KeepAwakeService
from platform_win.window_provider import MockWindowProvider, Win32WindowProvider


@dataclass
class PlatformServices:
    keep_awake: KeepAwakeService
    window_provider: CompositeWindowProvider
    input_controller: InputController
    is_windows: bool


def create_platform_services(logger: logging.Logger | None = None) -> PlatformServices:
    is_win = sys.platform == "win32"
    if is_win:
        primary: WindowProvider = Win32WindowProvider(exclude_self=True)
        keep_awake: KeepAwakeService = Win32KeepAwakeService(logger=logger)
        input_ctrl: InputController = Win32InputController(logger=logger)
    else:
        primary = MockWindowProvider()
        keep_awake = MockKeepAwakeService(logger=logger)
        input_ctrl = MockInputController()

    return PlatformServices(
        keep_awake=keep_awake,
        window_provider=CompositeWindowProvider(primary),
        input_controller=input_ctrl,
        is_windows=is_win,
    )
