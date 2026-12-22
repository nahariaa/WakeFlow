"""Action: bring a selected window to the foreground."""

from __future__ import annotations

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult


class FocusWindowAction(TaskAction):
    action_id = "focus_window"
    display_name = "Focus Window"
    description = "Restores (if minimized) and brings the selected window to the front."
    requires_window = True
    category = "Window Automation"
    sort_order = 3

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(
                key="timeout_seconds",
                label="Focus timeout (sec)",
                param_type=ParamType.INT,
                default=5,
                min_value=1,
                max_value=30,
                description="Maximum time to keep retrying foreground focus.",
            ),
        ]

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        if task.target_window is None:
            return TaskExecutionResult(success=False, message="No target window configured.")
        if context.input_controller.is_workstation_locked():
            return TaskExecutionResult(
                success=False,
                message="Workstation is locked; cannot focus a window until unlocked.",
                retryable=True,
            )

        win = context.window_provider.resolve(task.target_window)
        if win is None:
            return TaskExecutionResult(
                success=False,
                message=f"Target window not found ({task.target_window.process_name}: {task.target_window.title_contains}).",
                retryable=True,
            )

        timeout = float(task.params.get("timeout_seconds", 5))
        if not context.input_controller.focus_window(win.handle, timeout_seconds=timeout):
            return TaskExecutionResult(
                success=False,
                message=f"Could not bring '{win.title}' to foreground.",
                retryable=True,
            )

        return TaskExecutionResult(success=True, message=f"Focused '{win.title}' ({win.process_name}).")
