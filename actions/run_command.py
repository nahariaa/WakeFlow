"""Action: execute a shell/CLI command directly (works even when the Windows screen is locked)."""

from __future__ import annotations

import os
import subprocess
import sys

from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TaskExecutionResult


class RunCommandAction(TaskAction):
    action_id = "run_command"
    display_name = "Run Command / CLI (Works While Locked)"
    description = (
        "Runs a PowerShell/shell command headlessly without requiring window focus or an unlocked screen. "
        "Ideal for Codex CLI resume commands, scripts, and scheduled jobs."
    )
    requires_window = False
    category = "CLI & Scripts"

    def parameters(self) -> list[ActionParam]:
        default_shell = "powershell" if sys.platform == "win32" else "sh"
        return [
            ActionParam(
                key="command",
                label="Command to run",
                param_type=ParamType.TEXT,
                default="",
                required=True,
                description='Example: codex exec resume <SESSION_ID> "Continue from where you stopped."',
            ),
            ActionParam(
                key="working_dir",
                label="Working directory",
                param_type=ParamType.PATH,
                default="",
                description="Leave blank to use current directory.",
            ),
            ActionParam(
                key="shell",
                label="Shell",
                param_type=ParamType.CHOICE,
                default=default_shell,
                choices=("powershell", "pwsh", "cmd", "sh"),
            ),
            ActionParam(
                key="timeout_seconds",
                label="Timeout (sec, 0 = none)",
                param_type=ParamType.INT,
                default=0,
                min_value=0,
                max_value=86400,
            ),
        ]

    def _build_argv(self, command: str, shell_name: str) -> list[str]:
        if shell_name == "powershell":
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command]
        if shell_name == "pwsh":
            return ["pwsh", "-NoProfile", "-Command", command]
        if shell_name == "cmd":
            return ["cmd.exe", "/c", command]
        return ["/bin/sh", "-c", command]

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        command = str(task.params.get("command", "")).strip()
        if not command:
            return TaskExecutionResult(success=False, message="Command is empty.")

        cwd = str(task.params.get("working_dir", "")).strip() or None
        if cwd and not os.path.isdir(cwd):
            return TaskExecutionResult(success=False, message=f"Working directory does not exist: {cwd}")

        shell_name = str(task.params.get("shell", "powershell" if sys.platform == "win32" else "sh"))
        timeout_val = int(task.params.get("timeout_seconds", 0))
        timeout = timeout_val if timeout_val > 0 else None

        argv = self._build_argv(command, shell_name)
        context.logger.info("Running command via %s (cwd=%s): %s", shell_name, cwd or "<default>", command)

        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except FileNotFoundError as exc:
            return TaskExecutionResult(success=False, message=f"Shell executable not found: {exc}")

        output_chunks: list[str] = []
        try:
            stdout, _ = proc.communicate(timeout=timeout)
            if stdout:
                output_chunks.append(stdout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, _ = proc.communicate()
            if stdout:
                output_chunks.append(stdout)
            return TaskExecutionResult(
                success=False,
                message=f"Command timed out after {timeout}s.",
                output="".join(output_chunks)[-4000:],
                retryable=True,
            )

        combined = "".join(output_chunks)
        tail = combined[-4000:] if len(combined) > 4000 else combined
        if tail.strip():
            context.logger.info("Command output:\n%s", tail.strip())

        if proc.returncode == 0:
            return TaskExecutionResult(
                success=True,
                message="Command exited with code 0.",
                output=tail,
            )

        return TaskExecutionResult(
            success=False,
            message=f"Command exited with code {proc.returncode}.",
            output=tail,
            retryable=False,  # Retries controlled by RetryPolicy.retry_on_pattern
        )
