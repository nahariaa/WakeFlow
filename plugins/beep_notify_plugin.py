"""Example drop-in plugin: plays a system beep and records a custom message when scheduled."""

from __future__ import annotations

import sys

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult


class BeepNotifyAction(TaskAction):
    action_id = "plugin_beep_notify"
    display_name = "Beep & Log Alert (Plugin Example)"
    description = "Demonstrates a drop-in plugin. Plays a beep sound and logs a custom alert message."
    requires_window = False
    category = "Plugins"

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(
                key="message",
                label="Alert message",
                param_type=ParamType.STRING,
                default="WakeFlow task completed!",
                required=True,
            ),
            ActionParam(
                key="beep_count",
                label="Beep count",
                param_type=ParamType.INT,
                default=2,
                min_value=1,
                max_value=10,
            ),
        ]

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        msg = str(task.params.get("message", "Alert!"))
        count = max(1, int(task.params.get("beep_count", 2)))
        if sys.platform == "win32":
            try:
                import winsound

                for _ in range(count):
                    winsound.Beep(880, 180)
            except Exception as exc:
                context.logger.warning("Beep failed: %s", exc)
        context.logger.info("Plugin alert: %s", msg)
        return TaskExecutionResult(success=True, message=f"Alert sent ({count} beep(s)): {msg}")


def register(action_registry) -> None:
    action_registry.register(BeepNotifyAction())
