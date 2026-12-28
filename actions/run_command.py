"""Action: execute a shell/CLI command headlessly or in a new interactive terminal window."""

from __future__ import annotations

import os
import sys

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult
from core.process_utils import (
    is_tty_required_error,
    launch_in_new_terminal,
    run_captured_command,
    summarize_error_output,
)


class RunCommandAction(TaskAction):
    action_id = "run_command"
    display_name = "Run Command / CLI"
    description = (
        "Runs a command in a NEW process (NOT inside the selected window). "
        "Use 'headless_captured' for scripts/codex exec resume (works while locked + retries), "
        "or 'new_terminal_window' for interactive TUIs like 'codex resume'."
    )
    requires_window = False
    target_hint = "(Not used — runs as its own process/window, not in the selected window)"
    category = "CLI & Scripts"
    sort_order = 1

    def parameters(self) -> list[ActionParam]:
        default_shell = "powershell" if sys.platform == "win32" else "sh"
        return [
            ActionParam(
                key="command",
                label="Command to run",
                param_type=ParamType.TEXT,
                default="",
                required=True,
                description='Headless example: codex exec resume <SESSION_ID> "Continue."  |  Interactive: codex resume',
            ),
            ActionParam(
                key="execution_mode",
                label="Execution mode",
                param_type=ParamType.CHOICE,
                default="headless_captured",
                choices=("headless_captured", "new_terminal_window"),
                choice_labels={
                    "headless_captured": "Run in Background (Logs + retries, works while locked)",
                    "new_terminal_window": "Open New Terminal Window (Interactive TUIs)",
                },
                description="Use New Terminal Window for interactive apps like 'codex resume' or REPLs.",
            ),
            ActionParam(
                key="working_dir",
                label="Working directory",
                param_type=ParamType.PATH,
                default="",
                description="Recommended: pick your project folder. Blank uses WakeFlow's folder.",
            ),
            ActionParam(
                key="shell",
                label="Shell",
                param_type=ParamType.CHOICE,
                default=default_shell,
                choices=("powershell", "pwsh", "cmd", "sh"),
                choice_labels={
                    "powershell": "Windows PowerShell",
                    "pwsh": "PowerShell 7 (pwsh)",
                    "cmd": "Command Prompt (cmd)",
                    "sh": "POSIX Shell (sh)",
                },
            ),
            ActionParam(
                key="timeout_seconds",
                label="Timeout (sec, 0 = none)",
                param_type=ParamType.INT,
                default=0,
                min_value=0,
                max_value=86400,
                visible_when={"execution_mode": ("headless_captured",)},
                description="Kills the background process if it runs longer than this.",
            ),
        ]

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        command = str(task.params.get("command", "")).strip()
        if not command:
            return TaskExecutionResult(success=False, message="Command is empty.")

        cwd = str(task.params.get("working_dir", "")).strip()
        if cwd and not os.path.isdir(cwd):
            return TaskExecutionResult(success=False, message=f"Working directory does not exist: {cwd}")

        shell_name = str(task.params.get("shell", "powershell" if sys.platform == "win32" else "sh"))
        execution_mode = str(task.params.get("execution_mode", "headless_captured"))

        if execution_mode == "new_terminal_window":
            context.logger.info(
                "Launching interactive %s terminal (cwd=%s): %s",
                shell_name,
                cwd or "<default>",
                command,
            )
            try:
                pid = launch_in_new_terminal(command, shell_name=shell_name, working_dir=cwd)
            except FileNotFoundError as exc:
                return TaskExecutionResult(success=False, message=f"Shell executable not found: {exc}")
            except Exception as exc:
                return TaskExecutionResult(success=False, message=f"Failed to launch terminal: {exc}")
            return TaskExecutionResult(
                success=True,
                message=f"Opened new interactive {shell_name} window (PID {pid}).",
            )

        timeout_val = int(task.params.get("timeout_seconds", 0))
        context.logger.info("Running headless command via %s (cwd=%s): %s", shell_name, cwd or "<default>", command)

        try:
            returncode, tail, timed_out = run_captured_command(
                command,
                shell_name=shell_name,
                working_dir=cwd,
                timeout_seconds=timeout_val,
            )
        except FileNotFoundError as exc:
            return TaskExecutionResult(success=False, message=f"Shell executable not found: {exc}")

        if timed_out:
            if tail.strip():
                context.logger.warning("Command output before timeout:\n%s", tail.strip())
            summary = summarize_error_output(tail)
            msg = f"Command timed out after {timeout_val}s."
            if summary:
                msg += f" Last output: {summary}"
            return TaskExecutionResult(
                success=False,
                message=msg,
                output=tail,
                retryable=True,
            )

        if returncode == 0:
            if tail.strip():
                context.logger.info("Command output:\n%s", tail.strip())
            return TaskExecutionResult(
                success=True,
                message="Command exited with code 0.",
                output=tail,
            )

        if tail.strip():
            context.logger.error("Command output (exit %s):\n%s", returncode, tail.strip())
        else:
            context.logger.error("Command exited with code %s and produced no stdout/stderr output.", returncode)

        if is_tty_required_error(tail):
            return TaskExecutionResult(
                success=False,
                message=(
                    "Command needs an interactive terminal ('stdout is not a terminal'). "
                    "Set Execution mode to 'new_terminal_window', use 'codex exec resume <ID> \"...\"', "
                    "or use the '[Codex CLI] Resume Codex Session' action."
                ),
                output=tail,
                retryable=False,
            )

        summary = summarize_error_output(tail)
        message = (
            f"Command exited with code {returncode}: {summary}"
            if summary
            else f"Command exited with code {returncode} (no stdout/stderr output captured)."
        )
        return TaskExecutionResult(
            success=False,
            message=message,
            output=tail,
            retryable=False,  # Retries controlled by RetryPolicy.retry_on_pattern
        )
