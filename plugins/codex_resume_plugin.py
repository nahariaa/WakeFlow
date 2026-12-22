"""Drop-in plugin tailored for resuming OpenAI Codex CLI sessions reliably."""

from __future__ import annotations

import os
import sys
from typing import Optional

from actions.send_text import SendTextAction
from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TargetWindowMatcher, TaskExecutionResult
from core.process_utils import is_tty_required_error, launch_in_new_terminal, ps_single_quote, run_captured_command


def build_codex_command(
    mode: str,
    session_id: str = "",
    prompt: str = "",
    sandbox: str = "inherit_saved",
    use_all_flag: bool = False,
    only_send_prompt: bool = False,
) -> str:
    """Build a safe PowerShell-ready Codex CLI resume command string."""
    sid = session_id.strip()
    msg = prompt.strip()

    if mode == "type_into_selected_window" and only_send_prompt:
        return msg or "continue"

    if mode == "exec_resume_headless":
        parts = ["codex", "exec", "resume"]
        if sandbox and sandbox != "inherit_saved":
            parts.extend(["--sandbox", sandbox])
        if sid:
            parts.append(ps_single_quote(sid))
        else:
            parts.append("--last")
            if use_all_flag:
                parts.append("--all")
        if msg:
            parts.append(ps_single_quote(msg))
        return " ".join(parts)

    # interactive_new_terminal or type_into_selected_window (full resume command)
    parts = ["codex", "resume"]
    if sid:
        parts.append(ps_single_quote(sid))
    else:
        parts.append("--last")
        if use_all_flag:
            parts.append("--all")
    if msg:
        parts.append(ps_single_quote(msg))
    return " ".join(parts)


class CodexResumeAction(TaskAction):
    action_id = "plugin_codex_resume"
    display_name = "Resume Codex CLI Session"
    description = (
        "Purpose-built Codex CLI helper. Use 'exec_resume_headless' (best overnight: works while locked + retries), "
        "'interactive_new_terminal' (opens a real PowerShell window for 'codex resume'), or "
        "'type_into_selected_window' (types into your already-open PowerShell/Codex window)."
    )
    requires_window = False
    target_hint = "Optional — only used when Mode is 'type_into_selected_window'"
    category = "Codex CLI"
    sort_order = 1

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(
                key="mode",
                label="Resume mode",
                param_type=ParamType.CHOICE,
                default="exec_resume_headless",
                choices=("exec_resume_headless", "interactive_new_terminal", "type_into_selected_window"),
            ),
            ActionParam(
                key="session_id",
                label="Session ID (blank = --last)",
                param_type=ParamType.STRING,
                default="",
                description="Copy from /status inside Codex. Leave blank to resume the latest session in Working directory.",
            ),
            ActionParam(
                key="prompt",
                label="Follow-up prompt",
                param_type=ParamType.TEXT,
                default="Continue from where you stopped and finish the ongoing task.",
                description="Required for exec_resume_headless. Optional for interactive_new_terminal.",
            ),
            ActionParam(
                key="working_dir",
                label="Project folder (working_dir)",
                param_type=ParamType.PATH,
                default="",
                description="Recommended: select the repo where your Codex session started.",
            ),
            ActionParam(
                key="sandbox",
                label="Sandbox override (exec mode)",
                param_type=ParamType.CHOICE,
                default="inherit_saved",
                choices=("inherit_saved", "workspace-write", "read-only", "danger-full-access"),
                description="Codex CLI >= 0.172 inherits saved session permissions. On older versions choose workspace-write.",
            ),
            ActionParam(
                key="use_all_flag",
                label="Add --all when using --last",
                param_type=ParamType.BOOL,
                default=False,
                description="Searches sessions across all folders if Working directory doesn't match.",
            ),
            ActionParam(
                key="only_send_prompt",
                label="Window mode: only type prompt (Codex still open)",
                param_type=ParamType.BOOL,
                default=False,
                description="Check this if Codex is still open and waiting at its composer prompt.",
            ),
            ActionParam(
                key="input_method",
                label="Window mode: input method",
                param_type=ParamType.CHOICE,
                default="clipboard_ctrl_v",
                choices=("clipboard_ctrl_v", "clipboard_shift_insert", "unicode_sendinput"),
            ),
            ActionParam(
                key="timeout_seconds",
                label="Timeout (sec, exec mode, 0 = none)",
                param_type=ParamType.INT,
                default=0,
                min_value=0,
                max_value=86400,
            ),
        ]

    def validate(self, params: dict, target_window: Optional[TargetWindowMatcher]) -> Optional[str]:
        mode = str(params.get("mode", "exec_resume_headless"))
        prompt = str(params.get("prompt", "")).strip()
        cwd = str(params.get("working_dir", "")).strip()

        if mode == "exec_resume_headless" and not prompt:
            return "Follow-up prompt is required for exec_resume_headless mode."
        if mode == "type_into_selected_window":
            if target_window is None or (not target_window.handle and not target_window.process_name and not target_window.title_contains):
                return "Select your PowerShell / Windows Terminal window on the left for type_into_selected_window mode."
        if cwd and mode != "type_into_selected_window" and not os.path.isdir(cwd):
            return f"Project folder does not exist: {cwd}"
        return None

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        mode = str(task.params.get("mode", "exec_resume_headless"))
        session_id = str(task.params.get("session_id", ""))
        prompt = str(task.params.get("prompt", ""))
        cwd = str(task.params.get("working_dir", "")).strip()
        sandbox = str(task.params.get("sandbox", "inherit_saved"))
        use_all = bool(task.params.get("use_all_flag", False))
        only_prompt = bool(task.params.get("only_send_prompt", False))

        cmd = build_codex_command(
            mode=mode,
            session_id=session_id,
            prompt=prompt,
            sandbox=sandbox,
            use_all_flag=use_all,
            only_send_prompt=only_prompt,
        )

        if mode == "type_into_selected_window":
            sub_task = ScheduledTask(
                name=task.name,
                action_id="send_text",
                scheduled_at=task.scheduled_at,
                target_window=task.target_window,
                params={
                    "text": cmd,
                    "method": str(task.params.get("input_method", "clipboard_ctrl_v")),
                    "press_enter": True,
                    "focus_delay_ms": 350,
                    "restore_clipboard": True,
                },
            )
            return SendTextAction().execute(sub_task, context)

        shell_name = "powershell" if sys.platform == "win32" else "sh"

        if mode == "interactive_new_terminal":
            context.logger.info("Launching interactive Codex terminal (cwd=%s): %s", cwd or "<default>", cmd)
            try:
                pid = launch_in_new_terminal(cmd, shell_name=shell_name, working_dir=cwd)
            except Exception as exc:
                return TaskExecutionResult(success=False, message=f"Failed to launch PowerShell: {exc}")
            return TaskExecutionResult(
                success=True,
                message=f"Opened new interactive PowerShell running Codex (PID {pid}): {cmd}",
            )

        timeout_val = int(task.params.get("timeout_seconds", 0))
        context.logger.info("Running Codex headless (cwd=%s): %s", cwd or "<default>", cmd)
        try:
            returncode, tail, timed_out = run_captured_command(
                cmd,
                shell_name=shell_name,
                working_dir=cwd,
                timeout_seconds=timeout_val,
            )
        except FileNotFoundError as exc:
            return TaskExecutionResult(success=False, message=f"Could not launch shell: {exc}")

        if timed_out:
            return TaskExecutionResult(
                success=False,
                message=f"Codex exec timed out after {timeout_val}s.",
                output=tail,
                retryable=True,
            )

        if tail.strip():
            context.logger.info("Codex output:\n%s", tail.strip())

        if returncode == 0:
            return TaskExecutionResult(success=True, message="Codex exec completed (exit 0).", output=tail)

        if is_tty_required_error(tail):
            return TaskExecutionResult(
                success=False,
                message=(
                    "This Codex CLI version reported 'stdout is not a terminal'. "
                    "Switch Resume mode to 'interactive_new_terminal' or 'type_into_selected_window'."
                ),
                output=tail,
                retryable=False,
            )

        return TaskExecutionResult(
            success=False,
            message=f"Codex exited with code {returncode}.",
            output=tail,
            retryable=False,
        )


def register(action_registry) -> None:
    action_registry.register(CodexResumeAction())
