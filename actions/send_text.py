"""Action: focus a target window, send text via SendInput or Clipboard, and optionally press Enter."""

from __future__ import annotations

import time

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult


class SendTextAction(TaskAction):
    action_id = "send_text"
    display_name = "Type Text into Window (+ Enter)"
    description = (
        "Restores and focuses the selected window, checks elevation/focus, "
        "types or pastes your text, and optionally presses Enter. "
        "(Win32 cannot confirm text receipt inside the target app; verify once with 'Test in 5s'.)"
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

        context.logger.info(
            "Resolved target: HWND=0x%X, PID=%d, process=%s, title=%r, minimized=%s",
            win.handle,
            win.process_id,
            win.process_name,
            win.title,
            win.is_minimized,
        )

        if context.input_controller.is_target_elevated_blocked(win.handle):
            return TaskExecutionResult(
                success=False,
                message=(
                    f"Target window '{win.title}' is running as Administrator while WakeFlow is not. "
                    "Windows UIPI silently blocks simulated typing into elevated windows. "
                    "Run WakeFlow as Administrator, or use '[Codex CLI] Resume Codex Session' in background mode."
                ),
                retryable=False,
            )

        if not context.input_controller.focus_window(win.handle, timeout_seconds=5.0):
            fg = context.input_controller.get_foreground_window()
            context.logger.warning(
                "Focus failed for HWND=0x%X (current foreground=0x%X).", win.handle, fg
            )
            return TaskExecutionResult(
                success=False,
                message=f"Could not verify foreground focus on '{win.title}'. Aborted so nothing is typed into the wrong window.",
                retryable=True,
            )

        context.logger.info("Foreground focus verified on HWND=0x%X.", win.handle)

        focus_delay = max(0, int(task.params.get("focus_delay_ms", 350)))
        if focus_delay > 0:
            time.sleep(focus_delay / 1000.0)

        if context.is_cancelled():
            return TaskExecutionResult(success=False, message="Cancelled before sending input.")

        # Re-verify foreground handle right before sending keys.
        fg_now = context.input_controller.get_foreground_window()
        if fg_now != win.handle:
            context.logger.warning(
                "Focus drifted from HWND=0x%X to HWND=0x%X before typing.", win.handle, fg_now
            )
            return TaskExecutionResult(
                success=False,
                message=f"Focus drifted away from '{win.title}' before typing; aborted safely.",
                retryable=True,
            )

        method = str(task.params.get("method", "clipboard_ctrl_v"))
        restore_clipboard = bool(task.params.get("restore_clipboard", True))
        char_delay = max(0, int(task.params.get("char_delay_ms", 0)))
        press_enter = bool(task.params.get("press_enter", True))

        preview = text.replace("\r", " ").replace("\n", " ")
        if len(preview) > 80:
            preview = preview[:77] + "..."
        context.logger.info(
            "Dispatching %d char(s) via %s (press_enter=%s, restore_clipboard=%s): %r",
            len(text),
            method,
            press_enter,
            restore_clipboard,
            preview,
        )

        if method == "clipboard_ctrl_v":
            context.input_controller.paste_text(text, shortcut="ctrl+v", restore_clipboard=restore_clipboard)
        elif method == "clipboard_shift_insert":
            context.input_controller.paste_text(text, shortcut="shift+insert", restore_clipboard=restore_clipboard)
        else:
            context.input_controller.send_unicode_text(text, delay_ms=char_delay)

        if press_enter:
            # Give async terminals (Windows Terminal / ConPTY / Codex CLI) time to commit pasted text.
            time.sleep(0.30)
            fg_before_enter = context.input_controller.get_foreground_window()
            if fg_before_enter == win.handle:
                context.input_controller.send_hotkey("enter")
                context.logger.info("Sent Enter key to HWND=0x%X.", win.handle)
            else:
                context.logger.warning(
                    "Skipped Enter key because focus moved from 0x%X to 0x%X.", win.handle, fg_before_enter
                )
                return TaskExecutionResult(
                    success=False,
                    message=f"Dispatched text to '{win.title}', but focus drifted before pressing Enter.",
                    retryable=False,
                )

        return TaskExecutionResult(
            success=True,
            message=(
                f"Dispatched {len(text)} char(s) ({method}) to '{win.title}'"
                + (" + Enter" if press_enter else "")
                + " — check target window to confirm."
            ),
        )
