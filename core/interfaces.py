"""Extension interfaces (ABCs) keeping WakeFlow modular and pluggable."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import re
from typing import Any, Callable, Optional
import logging

from core.models import (
    ActionParam,
    ScheduledTask,
    TargetWindowMatcher,
    TaskExecutionResult,
    WindowInfo,
)

_STATUS_PREFIX_RE = re.compile(r"^[●•✳*⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏\s]+")


def _normalize_window_title(text: str) -> str:
    return _STATUS_PREFIX_RE.sub("", text).strip().lower()


class KeepAwakeService(ABC):
    """Prevents OS sleep/hibernate (and optionally display sleep)."""

    @abstractmethod
    def set_enabled(self, system_awake: bool, display_awake: bool = False) -> None:
        """Enable or disable keep-awake assertions."""

    @abstractmethod
    def is_system_awake(self) -> bool:
        """Return whether system sleep is currently inhibited."""

    @abstractmethod
    def is_display_awake(self) -> bool:
        """Return whether display sleep is currently inhibited."""

    @abstractmethod
    def shutdown(self) -> None:
        """Release all OS assertions cleanly."""


class WindowProvider(ABC):
    """Discovers open windows (or virtual targets such as browser tabs via custom providers)."""

    provider_id: str = "base"
    display_name: str = "Base Window Provider"

    @abstractmethod
    def list_windows(self, include_hidden: bool = False) -> list[WindowInfo]:
        """Return currently open windows/targets."""

    @abstractmethod
    def is_valid(self, handle: int) -> bool:
        """Return True if the handle still refers to an existing window."""

    def resolve(self, matcher: TargetWindowMatcher) -> Optional[WindowInfo]:
        """Resolve a saved target matcher to a live window, with optional title/process fallback."""
        windows = self.list_windows(include_hidden=False)
        if matcher.handle:
            for win in windows:
                if win.handle == matcher.handle:
                    # If both HWND and process name match (or no process name recorded), trust it.
                    if not matcher.process_name or win.process_name.lower() == matcher.process_name.lower():
                        return win
        if not matcher.allow_fallback_match:
            return None

        target_proc = matcher.process_name.lower().strip()
        target_title = _normalize_window_title(matcher.title_contains)
        target_class = matcher.class_name.lower().strip()

        scored: list[tuple[int, WindowInfo]] = []
        for win in windows:
            score = 0
            title_matched = False
            if target_proc and win.process_name.lower() == target_proc:
                score += 4
            if target_class and win.class_name.lower() == target_class:
                score += 2
            if target_title:
                win_title = _normalize_window_title(win.title)
                if win_title == target_title:
                    score += 6
                    title_matched = True
                elif target_title in win_title:
                    score += 3
                    title_matched = True
                if not title_matched:
                    # Never fall back to a different tab/terminal of the same process.
                    continue
            if score >= 4:
                scored.append((score, win))

        if not scored:
            return None
        scored.sort(key=lambda pair: pair[0], reverse=True)
        top_score = scored[0][0]
        if sum(1 for score, _ in scored if score == top_score) > 1:
            # Refuse to guess when multiple open windows tie equally (e.g., two identical titles).
            return None
        return scored[0][1]


class InputController(ABC):
    """Platform adapter for focusing windows and delivering keyboard/clipboard input."""

    @abstractmethod
    def focus_window(self, handle: int, timeout_seconds: float = 3.0) -> bool:
        """Restore and bring window to foreground, returning True only when verified."""

    @abstractmethod
    def get_foreground_window(self) -> int:
        """Return the HWND of the currently active foreground window."""

    @abstractmethod
    def is_workstation_locked(self) -> bool:
        """Return True if the interactive desktop is locked (best-effort)."""

    def is_target_elevated_blocked(self, handle: int) -> bool:
        """Return True if target window runs elevated while WakeFlow does not (UIPI blocks SendInput)."""
        return False

    @abstractmethod
    def send_unicode_text(self, text: str, delay_ms: int = 0) -> None:
        """Type Unicode text using OS keyboard injection."""

    @abstractmethod
    def paste_text(self, text: str, shortcut: str = "ctrl+v", restore_clipboard: bool = True) -> None:
        """Paste text via the OS clipboard and optionally restore prior clipboard contents."""

    @abstractmethod
    def send_hotkey(self, combo: str) -> None:
        """Send a key or hotkey combo such as 'enter', 'ctrl+c', 'shift+insert'."""


@dataclass
class ExecutionContext:
    """Dependencies injected into every TaskAction.execute() call."""

    window_provider: WindowProvider
    input_controller: InputController
    keep_awake: KeepAwakeService
    logger: logging.Logger
    cancel_check: Callable[[], bool] = lambda: False

    def is_cancelled(self) -> bool:
        return bool(self.cancel_check())


class TaskAction(ABC):
    """Base class for all built-in and user-defined plugin actions."""

    action_id: str = ""
    display_name: str = ""
    description: str = ""
    requires_window: bool = False
    target_hint: str = ""
    category: str = "General"
    sort_order: int = 100

    def parameters(self) -> list[ActionParam]:
        """Return parameter definitions used for validation and dynamic GUI rendering."""
        return []

    def uses_target_window(self, params: dict[str, Any]) -> bool:
        """Return True if the selected STEP 1 window will actually be used for these params."""
        return self.requires_window

    def has_window_mode(self) -> bool:
        """Return True if this action targets a STEP 1 window in at least one mode."""
        return self.requires_window or bool(self.target_hint)

    def get_target_hint(self, params: dict[str, Any]) -> str:
        """Return guidance explaining how the STEP 1 window applies to these params."""
        return self.target_hint

    def describe_target(self, task: ScheduledTask) -> str:
        """Return a truthful concise target label for task tables and details."""
        if task.target_window is not None and self.uses_target_window(task.params):
            return f"{task.target_window.process_name}: {task.target_window.title_contains}"
        return "(none)"

    def acquires_input_lock(self, task: ScheduledTask) -> bool:
        """Return True when this execution uses shared desktop focus/clipboard/keyboard state."""
        return self.uses_target_window(task.params)

    def validate(self, params: dict[str, Any], target_window: Optional[TargetWindowMatcher]) -> Optional[str]:
        """Return an error string if invalid, else None."""
        if self.requires_window and (target_window is None or (not target_window.handle and not target_window.process_name and not target_window.title_contains)):
            return f"Action '{self.display_name}' requires selecting a target window."
        for param in self.parameters():
            val = params.get(param.key, param.default)
            if param.required and (val is None or str(val).strip() == ""):
                return f"Parameter '{param.label}' is required."
        return None

    @abstractmethod
    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        """Perform the task action and return a structured result."""


class TaskStore(ABC):
    """Persistence backend for scheduled tasks and application settings."""

    @abstractmethod
    def load_tasks(self) -> list[ScheduledTask]:
        ...

    @abstractmethod
    def save_tasks(self, tasks: list[ScheduledTask]) -> None:
        ...

    @abstractmethod
    def load_settings(self) -> dict[str, Any]:
        ...

    @abstractmethod
    def save_settings(self, settings: dict[str, Any]) -> None:
        ...
