"""Action: focus a target window and send a key or hotkey combination."""

from __future__ import annotations

import time

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TargetWindowMatcher, TaskExecutionResult
from platform_win.win32_defs import parse_hotkey_combo


class SendHotkeyAction(TaskAction):
    action_id = "send_hotkey"
    display_name = "Send Key / Hotkey to Window"
    description = "Focuses the selected window and presses a key or shortcut (e.g. enter, ctrl+r, ctrl+c, alt+f4)."
    requires_window = True
    category = "Window Automation"
    sort_order = 2

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(
                key="combo",
                label="Key / Hotkey combo",
                param_type=ParamType.STRING,
                default="enter",
                required=True,
                description="Examples: enter, tab, esc, ctrl+c, ctrl+shift+p, alt+f4, f5",
            ),
            ActionParam(
                key="repeat",
                label="Repeat count",
                param_type=ParamType.INT,
                default=1,
                min_value=1,
                max_value=20,
            ),
            ActionParam(
                key="focus_delay_ms",
                label="Pause after focus (ms)",
                param_type=ParamType.INT,
                default=300,
                min_value=0,
                max_value=5000,
            ),
        ]

    def validate(self, params: dict, target_window: TargetWindowMatcher | None) -> str | None:
        err = super().validate(params, target_window)
        if err:
            return err
        try:
            parse_hotkey_combo(str(params.get("combo", "")))
        except ValueError as exc:
            return str(exc)
        return None

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        if task.target_window is None:
            return TaskExecutionResult(success=False, message="No target window configured.")
        if context.input_controller.is_workstation_locked():
            return TaskExecutionResult(
                success=False,
                message="Workstation is locked; cannot send hotkeys until unlocked.",
                retryable=True,
            )

        combo = str(task.params.get("combo", "")).strip()
        repeat = max(1, int(task.params.get("repeat", 1)))

        win = context.window_provider.resolve(task.target_window)
        if win is None:
            return TaskExecutionResult(
                success=False,
                message=f"Target window not found ({task.target_window.process_name}: {task.target_window.title_contains}).",
                retryable=True,
            )

        context.logger.info(
            "Resolved target: HWND=0x%X, PID=%d, process=%s, title=%r",
            win.handle,
            win.process_id,
            win.process_name,
            win.title,
        )

        if context.input_controller.is_target_elevated_blocked(win.handle):
            return TaskExecutionResult(
                success=False,
                message=(
                    f"Target window '{win.title}' is running as Administrator while WakeFlow is not. "
                    "Windows UIPI silently blocks simulated keys into elevated windows."
                ),
                retryable=False,
            )

        if not context.input_controller.focus_window(win.handle, timeout_seconds=5.0):
            return TaskExecutionResult(
                success=False,
                message=f"Could not focus '{win.title}'. Aborted safely.",
                retryable=True,
            )

        delay = max(0, int(task.params.get("focus_delay_ms", 300)))
        if delay > 0:
            time.sleep(delay / 1000.0)

        for idx in range(repeat):
            if context.is_cancelled():
                return TaskExecutionResult(success=False, message="Cancelled mid-sequence.")
            context.input_controller.send_hotkey(combo)
            context.logger.info("Sent hotkey '%s' (%d/%d) to HWND=0x%X.", combo, idx + 1, repeat, win.handle)
            if idx + 1 < repeat:
                time.sleep(0.15)

        return TaskExecutionResult(
            success=True,
            message=f"Dispatched '{combo}' x{repeat} to '{win.title}' — check target window to confirm.",
        )
