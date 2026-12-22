"""Action: focus a target window, send text via SendInput or Clipboard, and optionally press Enter."""

from __future__ import annotations

import time

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult


class SendTextAction(TaskAction):
    action_id = "send_text"
    display_name = "Type Text into Window (+ Enter)"
    description = (
        "Restores and focuses the selected window, verifies focus matches, "
        "types or pastes your text, and optionally presses Enter."
    )
    requires_window = True
    category = "Window Automation"
    sort_order = 1

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(
                key="text",
                label="Text / command to send",
                param_type=ParamType.TEXT,
                default="",
                required=True,
                description="Example: codex resume <SESSION_ID>  or  continue",
            ),
            ActionParam(
                key="method",
                label="Input method",
                param_type=ParamType.CHOICE,
                default="clipboard_ctrl_v",
                choices=("clipboard_ctrl_v", "clipboard_shift_insert", "unicode_sendinput"),
                choice_labels={
                    "clipboard_ctrl_v": "Clipboard Paste (Ctrl+V) — Fastest",
                    "clipboard_shift_insert": "Clipboard Paste (Shift+Insert) — Legacy consoles",
                    "unicode_sendinput": "Simulate Typing (Unicode) — Keeps clipboard untouched",
                },
                description="Clipboard paste is fastest and safest for long commands.",
            ),
            ActionParam(
                key="press_enter",
                label="Press Enter after text",
                param_type=ParamType.BOOL,
                default=True,
            ),
            ActionParam(
                key="focus_delay_ms",
                label="Pause after focus (ms)",
                param_type=ParamType.INT,
                default=350,
                min_value=0,
                max_value=5000,
                description="Lets terminals/browsers finish activating before typing.",
            ),
            ActionParam(
                key="restore_clipboard",
                label="Restore clipboard after paste",
                param_type=ParamType.BOOL,
                default=True,
                visible_when={"method": ("clipboard_ctrl_v", "clipboard_shift_insert")},
            ),
            ActionParam(
                key="char_delay_ms",
                label="Per-char delay (ms)",
                param_type=ParamType.INT,
                default=0,
                min_value=0,
                max_value=100,
                visible_when={"method": ("unicode_sendinput",)},
                description="Slows down typing slightly if an app drops rapid characters.",
            ),
        ]

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        if task.target_window is None:
            return TaskExecutionResult(success=False, message="No target window configured.")

        text = str(task.params.get("text", ""))
        if not text:
            return TaskExecutionResult(success=False, message="Text to send is empty.")

        if context.input_controller.is_workstation_locked():
            return TaskExecutionResult(
                success=False,
                message="Workstation is locked; Windows blocks simulated typing on the lock screen.",
                retryable=True,
            )

        win = context.window_provider.resolve(task.target_window)
        if win is None:
            return TaskExecutionResult(
                success=False,
                message=f"Target window not found ({task.target_window.process_name}: {task.target_window.title_contains}).",
                retryable=True,
            )

        if not context.input_controller.focus_window(win.handle, timeout_seconds=5.0):
            return TaskExecutionResult(
                success=False,
                message=f"Could not verify foreground focus on '{win.title}'. Aborted so nothing is typed into the wrong window.",
                retryable=True,
            )

        focus_delay = max(0, int(task.params.get("focus_delay_ms", 350)))
        if focus_delay > 0:
            time.sleep(focus_delay / 1000.0)

        if context.is_cancelled():
            return TaskExecutionResult(success=False, message="Cancelled before sending input.")

        # Re-verify foreground handle right before sending keys.
        if context.input_controller.get_foreground_window() != win.handle:
            return TaskExecutionResult(
                success=False,
                message=f"Focus drifted away from '{win.title}' before typing; aborted safely.",
                retryable=True,
            )

        method = str(task.params.get("method", "clipboard_ctrl_v"))
        restore_clipboard = bool(task.params.get("restore_clipboard", True))
        char_delay = max(0, int(task.params.get("char_delay_ms", 0)))
        press_enter = bool(task.params.get("press_enter", True))

        if method == "clipboard_ctrl_v":
            context.input_controller.paste_text(text, shortcut="ctrl+v", restore_clipboard=restore_clipboard)
        elif method == "clipboard_shift_insert":
            context.input_controller.paste_text(text, shortcut="shift+insert", restore_clipboard=restore_clipboard)
        else:
            context.input_controller.send_unicode_text(text, delay_ms=char_delay)

        if press_enter:
            time.sleep(0.1)
            context.input_controller.send_hotkey("enter")

        return TaskExecutionResult(
            success=True,
            message=f"Sent {len(text)} char(s) to '{win.title}'" + (" and pressed Enter." if press_enter else "."),
        )
