"""Shared cross-platform process, shell-quoting, and terminal-launch helpers for actions & plugins."""

from __future__ import annotations

import base64
import re
import subprocess
import sys
from typing import Optional

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ERROR_LINE_RE = re.compile(
    r"error|usage limit|rate limit|429|401|403|unauthorized|forbidden|not inside a trusted|"
    r"not found|invalid|unexpected argument|unknown|failed|exception|denied|timed out",
    re.IGNORECASE,
)


def strip_ansi(text: str) -> str:
    """Remove ANSI color/control escape sequences from CLI output."""
    return _ANSI_ESCAPE_RE.sub("", text)


def summarize_error_output(output: str, max_len: int = 180) -> str:
    """Extract the most informative error line from CLI output for table/log summaries."""
    cleaned = strip_ansi(output or "")
    lines = [" ".join(ln.split()) for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return ""
    chosen = lines[-1]
    for line in reversed(lines):
        if _ERROR_LINE_RE.search(line):
            chosen = line
            break
    if len(chosen) > max_len:
        return chosen[: max_len - 3] + "..."
    return chosen


def ps_single_quote(value: str) -> str:
    """Safely wrap a string as a PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def encode_powershell_command(script: str) -> str:
    """Encode a PowerShell script as UTF-16LE Base64 for -EncodedCommand (zero quoting bugs)."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def build_powershell_script(command: str, working_dir: str = "", propagate_exit: bool = False) -> str:
    """Prefix a PowerShell command with Set-Location when working_dir is provided."""
    lines: list[str] = []
    if working_dir.strip():
        lines.append(f"Set-Location -LiteralPath {ps_single_quote(working_dir.strip())}")
    lines.append(command.strip())
    if propagate_exit:
        lines.append(
            "if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE } "
            "elseif (-not $?) { exit 1 }"
        )
    return "\n".join(lines)


def build_shell_argv(
    command: str,
    shell_name: str,
    working_dir: str = "",
    keep_open: bool = False,
) -> list[str]:
    """Build argv for headless or interactive execution across supported shells."""
    if shell_name in ("powershell", "pwsh"):
        exe = "powershell.exe" if shell_name == "powershell" else "pwsh"
        script = build_powershell_script(
            command,
            working_dir=working_dir if keep_open else "",
            propagate_exit=not keep_open,
        )
        encoded = encode_powershell_command(script)
        args = [exe]
        if keep_open:
            args.append("-NoExit")
        args.extend(["-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded])
        return args

    if shell_name == "cmd":
        flag = "/k" if keep_open else "/c"
        return ["cmd.exe", flag, command]

    return ["/bin/sh", "-c", command]


def launch_in_new_terminal(
    command: str,
    shell_name: str = "powershell",
    working_dir: str = "",
) -> int:
    """Spawn a new visible interactive terminal window with a real TTY and return its PID."""
    argv = build_shell_argv(command, shell_name=shell_name, working_dir=working_dir, keep_open=True)
    cwd: Optional[str] = working_dir.strip() or None

    kwargs: dict = {
        "cwd": cwd,
        "stdin": None,
        "stdout": None,
        "stderr": None,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(argv, **kwargs)
    return proc.pid


def run_captured_command(
    command: str,
    shell_name: str,
    working_dir: str = "",
    timeout_seconds: int = 0,
) -> tuple[Optional[int], str, bool]:
    """Run a command headlessly, returning (returncode, combined_output_tail, timed_out)."""
    argv = build_shell_argv(command, shell_name=shell_name, working_dir="", keep_open=False)
    cwd: Optional[str] = working_dir.strip() or None
    timeout: Optional[int] = timeout_seconds if timeout_seconds > 0 else None
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )

    try:
        stdout, _ = proc.communicate(timeout=timeout)
        combined = strip_ansi(stdout or "")
        return proc.returncode, combined[-4000:], False
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, _ = proc.communicate()
        combined = strip_ansi(stdout or "")
        return None, combined[-4000:], True


def is_tty_required_error(output: str) -> bool:
    """Detect interactive CLI errors caused by redirected/non-TTY stdout or stdin."""
    lower = output.lower()
    return any(
        marker in lower
        for marker in (
            "stdout is not a terminal",
            "stdin is not a terminal",
            "input is not a terminal",
            "output is not a terminal",
            "not a tty",
            "requires a terminal",
        )
    )
