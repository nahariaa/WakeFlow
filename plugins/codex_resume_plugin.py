"""Drop-in plugin tailored for resuming OpenAI Codex CLI sessions reliably."""

from __future__ import annotations

import os
import sys
from typing import Optional

from actions.send_text import SendTextAction
from core.interfaces import ExecutionContext, TaskAction
from core.models import ActionParam, ParamType, ScheduledTask, TargetWindowMatcher, TaskExecutionResult
from core.process_utils import (
    is_tty_required_error,
    launch_in_new_terminal,
    ps_single_quote,
    run_captured_command,
    summarize_error_output,
)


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
        parts = ["codex", "exec"]
        # Per Codex CLI docs, --sandbox belongs before the `resume` subcommand.
        if sandbox and sandbox != "inherit_saved":
            parts.extend(["--sandbox", sandbox])
        parts.append("resume")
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
    target_hint = "Only used when 'How to resume' is 'Type Into Selected Open Window'"
    category = "Codex CLI"
    sort_order = 1

    def parameters(self) -> list[ActionParam]:
        return [
            ActionParam(
                key="mode",
                label="How to resume",
                param_type=ParamType.CHOICE,
                default="exec_resume_headless",
                choices=("exec_resume_headless", "interactive_new_terminal", "type_into_selected_window"),
                choice_labels={
                    "exec_resume_headless": "Run in Background (Works while locked + auto-retry)",
                    "interactive_new_terminal": "Open New PowerShell Window (Interactive TUI)",
                    "type_into_selected_window": "Type Into Selected Open Window",
                },
            ),
            ActionParam(
                key="only_send_prompt",
                label="Codex is already open (only type prompt)",
                param_type=ParamType.BOOL,
                default=False,
                visible_when={"mode": ("type_into_selected_window",)},
                description="Leave unchecked if Codex exited and you want to run 'codex resume'.",
            ),
            ActionParam(
                key="session_id",
                label="Session ID (blank = latest)",
                param_type=ParamType.STRING,
                default="",
                description="Recommended with multiple Codexes — copy from /status inside the exact Codex you want.",
            ),
            ActionParam(
                key="prompt",
                label="Follow-up prompt",
                param_type=ParamType.TEXT,
                default="Continue from where you stopped and finish the ongoing task.",
                description="Sent right after resuming (optional for interactive PowerShell mode).",
            ),
            ActionParam(
                key="working_dir",
                label="Project folder",
                param_type=ParamType.PATH,
                default="",
                visible_when={"mode": ("exec_resume_headless", "interactive_new_terminal")},
                description="Required if Session ID is blank — folder where that Codex session started.",
            ),
            ActionParam(
                key="sandbox",
                label="Permissions override",
                param_type=ParamType.CHOICE,
                default="inherit_saved",
                choices=("inherit_saved", "workspace-write", "read-only", "danger-full-access"),
                choice_labels={
                    "inherit_saved": "Keep saved session permissions (CLI >= 0.172)",
                    "workspace-write": "Allow workspace edits (--sandbox workspace-write)",
                    "read-only": "Read-only inspection (--sandbox read-only)",
                    "danger-full-access": "Full access (advanced / container only)",
                },
                visible_when={"mode": ("exec_resume_headless",)},
                description="Codex CLI >= 0.172 keeps saved permissions automatically.",
            ),
            ActionParam(
                key="use_all_flag",
                label="Search all folders if using latest (--all)",
                param_type=ParamType.BOOL,
                default=False,
                description="Leave unchecked when running multiple Codexes to avoid hitting a different project.",
            ),
            ActionParam(
                key="input_method",
                label="Input method",
                param_type=ParamType.CHOICE,
                default="clipboard_ctrl_v",
                choices=("clipboard_ctrl_v", "clipboard_shift_insert", "unicode_sendinput"),
                choice_labels={
                    "clipboard_ctrl_v": "Clipboard Paste (Ctrl+V) — Fastest",
                    "clipboard_shift_insert": "Clipboard Paste (Shift+Insert)",
                    "unicode_sendinput": "Simulate Typing (Unicode)",
                },
                visible_when={"mode": ("type_into_selected_window",)},
            ),
            ActionParam(
                key="timeout_seconds",
                label="Timeout (sec, 0 = none)",
                param_type=ParamType.INT,
                default=0,
                min_value=0,
                max_value=86400,
                visible_when={"mode": ("exec_resume_headless",)},
            ),
        ]

    def uses_target_window(self, params: dict) -> bool:
        return str(params.get("mode", "exec_resume_headless")) == "type_into_selected_window"

    def get_target_hint(self, params: dict) -> str:
        if self.uses_target_window(params):
            return "Will type into this exact selected window"
        return (
            "Does NOT send to your selected window — uses Session ID / Project folder instead. "
            "Switch 'How to resume' to 'Type Into Selected Open Window' to target a window."
        )

    def describe_target(self, task: ScheduledTask) -> str:
        mode = str(task.params.get("mode", "exec_resume_headless"))
        if mode == "type_into_selected_window" and task.target_window is not None:
            return f"{task.target_window.process_name}: {task.target_window.title_contains}"
        prefix = "New terminal" if mode == "interactive_new_terminal" else "Headless"
        sid = str(task.params.get("session_id", "")).strip()
        cwd = str(task.params.get("working_dir", "")).strip()
        if sid:
            short_sid = f"{sid[:12]}…" if len(sid) > 12 else sid
            return f"{prefix}: session {short_sid}"
        if cwd:
            cleaned = cwd.rstrip("/\\")
            folder = cleaned.replace("\\", "/").rsplit("/", 1)[-1] or cwd
            return f"{prefix}: --last in {folder}"
        return f"{prefix}: --last (default folder)"

    def acquires_input_lock(self, task: ScheduledTask) -> bool:
        return self.uses_target_window(task.params)

    def validate(self, params: dict, target_window: Optional[TargetWindowMatcher]) -> Optional[str]:
        mode = str(params.get("mode", "exec_resume_headless"))
        session_id = str(params.get("session_id", "")).strip()
        prompt = str(params.get("prompt", "")).strip()
        cwd = str(params.get("working_dir", "")).strip()

        if mode == "exec_resume_headless" and not prompt:
            return "Follow-up prompt is required for exec_resume_headless mode."
        if mode == "type_into_selected_window":
            if target_window is None or (not target_window.handle and not target_window.process_name and not target_window.title_contains):
                return "Select your PowerShell / Windows Terminal window on the left for type_into_selected_window mode."
        else:
            if not session_id and not cwd:
                return (
                    "To avoid resuming the wrong Codex session when multiple Codexes are open, "
                    "either switch 'How to resume' to 'Type Into Selected Open Window', "
                    "paste the exact Session ID from /status, or select the Project folder."
                )
            if cwd and not os.path.isdir(cwd):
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
            summary = summarize_error_output(tail)
            if tail.strip():
                context.logger.warning("Codex output before timeout:\n%s", tail.strip())
            msg = f"Codex exec timed out after {timeout_val}s."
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
                context.logger.info("Codex output:\n%s", tail.strip())
            return TaskExecutionResult(success=True, message="Codex exec completed (exit 0).", output=tail)

        if tail.strip():
            context.logger.error("Codex output (exit %s):\n%s", returncode, tail.strip())
        else:
            context.logger.error("Codex exited with code %s and produced no stdout/stderr output.", returncode)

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

        summary = summarize_error_output(tail)
        message = (
            f"Codex exited with code {returncode}: {summary}"
            if summary
            else f"Codex exited with code {returncode} (no stdout/stderr output captured)."
        )
        return TaskExecutionResult(
            success=False,
            message=message,
            output=tail,
            retryable=False,
        )


def register(action_registry) -> None:
    action_registry.register(CodexResumeAction())
