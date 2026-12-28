"""Comprehensive unit tests covering models, registries, plugin loader, store, scheduler, actions, process utils, and Win32 ABI."""

from __future__ import annotations

import base64
import ctypes
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from actions.builtin import register_builtin_actions
from actions.run_command import RunCommandAction
from actions.send_hotkey import SendHotkeyAction
from actions.send_text import SendTextAction
from core.interfaces import ExecutionContext, TaskAction
from core.models import (
    ActionParam,
    ParamType,
    RetryPolicy,
    ScheduledTask,
    TargetWindowMatcher,
    TaskExecutionResult,
    TaskStatus,
    WindowInfo,
)
from core.plugin_loader import PluginLoader
from core.process_utils import (
    build_powershell_script,
    build_shell_argv,
    encode_powershell_command,
    is_tty_required_error,
    launch_in_new_terminal,
    ps_single_quote,
    strip_ansi,
    summarize_error_output,
)
from core.registry import ActionRegistry, CompositeWindowProvider
from core.scheduler import SchedulerService
from core.store import JsonTaskStore
from platform_win.input_controller import MockInputController
from platform_win.keep_awake import MockKeepAwakeService
from platform_win.win32_defs import (
    INPUT,
    KEYBDINPUT,
    MOUSEINPUT,
    expected_input_struct_size,
    parse_hotkey_combo,
)
from platform_win.window_provider import MockWindowProvider
from plugins.codex_resume_plugin import CodexResumeAction, build_codex_command
from ui.datetime_picker import (
    clock_vector_to_hour12,
    clock_vector_to_minute,
    format_countdown,
    format_friendly_datetime,
    parse_flexible_datetime,
)


class _FlakyAction(TaskAction):
    action_id = "test_flaky"
    display_name = "Flaky Test Action"

    def __init__(self, fail_times: int, message: str = "You hit usage limit") -> None:
        self.fail_times = fail_times
        self.message = message
        self.calls = 0

    def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
        self.calls += 1
        if self.calls <= self.fail_times:
            return TaskExecutionResult(success=False, message=self.message, output=self.message, retryable=False)
        return TaskExecutionResult(success=True, message="Recovered!")


class _ManualClock:
    def __init__(self, start: datetime) -> None:
        self.now = start
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += timedelta(seconds=seconds)


class WakeFlowCoreTests(unittest.TestCase):
    def test_win32_input_struct_abi_size(self) -> None:
        self.assertEqual(ctypes.sizeof(INPUT), expected_input_struct_size())
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(MOUSEINPUT), 32)
            self.assertEqual(ctypes.sizeof(KEYBDINPUT), 24)
            self.assertEqual(ctypes.sizeof(INPUT), 40)

    def test_hotkey_parser(self) -> None:
        self.assertEqual(parse_hotkey_combo("{ENTER}"), [0x0D])
        self.assertEqual(parse_hotkey_combo("ctrl+shift+p"), [0x11, 0x10, ord("P")])
        self.assertEqual(parse_hotkey_combo("alt+f4"), [0x12, 0x73])
        with self.assertRaises(ValueError):
            parse_hotkey_combo("ctrl+nonexistentkey")

    def test_window_fallback_resolution_requires_title_match(self) -> None:
        provider = MockWindowProvider(
            [
                WindowInfo(
                    handle=2001,
                    title="Check Figma access | Tushar",
                    process_id=2440,
                    process_name="WindowsTerminal.exe",
                    class_name="CASCADIA_HOSTING_WINDOW_CLASS",
                ),
                WindowInfo(
                    handle=2002,
                    title="Windows PowerShell",
                    process_id=2440,
                    process_name="WindowsTerminal.exe",
                    class_name="CASCADIA_HOSTING_WINDOW_CLASS",
                ),
            ]
        )
        # Old handle disappeared; should match the PowerShell window, NOT Figma window.
        matcher = TargetWindowMatcher(
            handle=9999,
            process_name="WindowsTerminal.exe",
            title_contains="PowerShell",
            class_name="CASCADIA_HOSTING_WINDOW_CLASS",
            allow_fallback_match=True,
        )
        resolved = provider.resolve(matcher)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.handle, 2002)  # type: ignore[union-attr]

        # If target title does not exist in any open window, refuse to match another window of same process!
        missing_title = TargetWindowMatcher(
            handle=9999,
            process_name="WindowsTerminal.exe",
            title_contains="Unique Missing Tab",
            class_name="CASCADIA_HOSTING_WINDOW_CLASS",
            allow_fallback_match=True,
        )
        self.assertIsNone(provider.resolve(missing_title))

        # When fallback disabled, stale handle returns None.
        strict_matcher = TargetWindowMatcher(handle=9999, process_name="WindowsTerminal.exe", allow_fallback_match=False)
        self.assertIsNone(provider.resolve(strict_matcher))

        # Shorter generic title ('Codex') must never steal a closed specific window ('Codex 2'),
        # leading status glyphs must normalize cleanly, and identical ties must return None.
        multi_codex = MockWindowProvider(
            [
                WindowInfo(handle=3001, title="Codex", process_id=100, process_name="WindowsTerminal.exe", class_name="CASCADIA_HOSTING_WINDOW_CLASS"),
                WindowInfo(handle=3002, title="● Codex 1", process_id=101, process_name="WindowsTerminal.exe", class_name="CASCADIA_HOSTING_WINDOW_CLASS"),
            ]
        )
        self.assertIsNone(
            multi_codex.resolve(
                TargetWindowMatcher(handle=9999, process_name="WindowsTerminal.exe", title_contains="Codex 2", class_name="CASCADIA_HOSTING_WINDOW_CLASS")
            )
        )
        matched_glyph = multi_codex.resolve(
            TargetWindowMatcher(handle=9999, process_name="WindowsTerminal.exe", title_contains="Codex 1", class_name="CASCADIA_HOSTING_WINDOW_CLASS")
        )
        self.assertIsNotNone(matched_glyph)
        self.assertEqual(matched_glyph.handle, 3002)  # type: ignore[union-attr]

        tied_provider = MockWindowProvider(
            [
                WindowInfo(handle=4001, title="Windows PowerShell", process_id=200, process_name="WindowsTerminal.exe", class_name="CASCADIA_HOSTING_WINDOW_CLASS"),
                WindowInfo(handle=4002, title="Windows PowerShell", process_id=201, process_name="WindowsTerminal.exe", class_name="CASCADIA_HOSTING_WINDOW_CLASS"),
            ]
        )
        self.assertIsNone(
            tied_provider.resolve(
                TargetWindowMatcher(handle=9999, process_name="WindowsTerminal.exe", title_contains="Windows PowerShell", class_name="CASCADIA_HOSTING_WINDOW_CLASS")
            )
        )

    def test_process_utils_encoding_and_tty_detection(self) -> None:
        self.assertEqual(ps_single_quote("D:\\O'Brien\\app"), "'D:\\O''Brien\\app'")
        script = build_powershell_script("codex resume --last 'Continue $now'", working_dir="D:\\My Projects\\App's")
        encoded = encode_powershell_command(script)
        decoded = base64.b64decode(encoded).decode("utf-16-le")
        self.assertIn("Set-Location -LiteralPath 'D:\\My Projects\\App''s'", decoded)
        self.assertIn("codex resume --last 'Continue $now'", decoded)

        argv = build_shell_argv("codex resume", "powershell", working_dir="D:\\Repo", keep_open=True)
        self.assertEqual(argv[0], "powershell.exe")
        self.assertIn("-NoExit", argv)
        self.assertIn("-EncodedCommand", argv)

        self.assertTrue(is_tty_required_error("Error: stdout is not a terminal"))
        self.assertFalse(is_tty_required_error("Exit code 1: syntax error"))

    def test_launch_in_new_terminal_does_not_pipe_stdout(self) -> None:
        fake_proc = MagicMock(pid=9876)
        with patch("core.process_utils.subprocess.Popen", return_value=fake_proc) as popen_mock:
            pid = launch_in_new_terminal("codex resume", shell_name="powershell", working_dir="")
            self.assertEqual(pid, 9876)
            _, kwargs = popen_mock.call_args
            self.assertIsNone(kwargs["stdin"])
            self.assertIsNone(kwargs["stdout"])
            self.assertIsNone(kwargs["stderr"])
            self.assertTrue(kwargs["close_fds"])

    def test_run_command_tty_error_gives_actionable_hint(self) -> None:
        ctx = ExecutionContext(MockWindowProvider(), MockInputController(locked=True), MockKeepAwakeService(), logger=self._null_logger())
        action = RunCommandAction()
        task = ScheduledTask(
            name="Interactive TUI fail",
            action_id="run_command",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            params={"command": "echo 'Error: stdout is not a terminal' && exit 1", "shell": "sh", "execution_mode": "headless_captured"},
        )
        res = action.execute(task, ctx)
        self.assertFalse(res.success)
        self.assertIn("new_terminal_window", res.message)
        self.assertIn("codex exec resume", res.message)

    def test_run_command_new_terminal_mode(self) -> None:
        ctx = ExecutionContext(MockWindowProvider(), MockInputController(), MockKeepAwakeService(), logger=self._null_logger())
        action = RunCommandAction()
        task = ScheduledTask(
            name="Launch TTY",
            action_id="run_command",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            params={"command": "codex resume", "shell": "powershell", "execution_mode": "new_terminal_window"},
        )
        with patch("actions.run_command.launch_in_new_terminal", return_value=4321) as mock_launch:
            res = action.execute(task, ctx)
            self.assertTrue(res.success)
            self.assertIn("4321", res.message)
            mock_launch.assert_called_once()

    def test_codex_resume_plugin_commands_and_validation(self) -> None:
        self.assertEqual(
            build_codex_command("exec_resume_headless", session_id="abc-123", prompt="Continue", sandbox="workspace-write"),
            "codex exec --sandbox workspace-write resume 'abc-123' 'Continue'",
        )
        self.assertEqual(
            build_codex_command("exec_resume_headless", session_id="", prompt="Continue", use_all_flag=True),
            "codex exec resume --last --all 'Continue'",
        )
        self.assertEqual(
            build_codex_command("interactive_new_terminal", session_id="abc-123", prompt=""),
            "codex resume 'abc-123'",
        )
        self.assertEqual(
            build_codex_command("type_into_selected_window", prompt="continue", only_send_prompt=True),
            "continue",
        )

        plugin = CodexResumeAction()
        self.assertIsNotNone(plugin.validate({"mode": "exec_resume_headless", "prompt": ""}, None))
        # Reject blank session_id + blank working_dir in headless/new-terminal modes (even if a window is passed).
        win_matcher = TargetWindowMatcher(handle=1001, process_name="WindowsTerminal.exe", title_contains="Codex 1")
        err_headless = plugin.validate({"mode": "exec_resume_headless", "prompt": "Continue"}, win_matcher)
        self.assertIsNotNone(err_headless)
        self.assertIn("wrong Codex session", err_headless)  # type: ignore[arg-type]
        self.assertIsNotNone(plugin.validate({"mode": "exec_resume_headless", "prompt": "Continue", "use_all_flag": True}, None))
        self.assertIsNotNone(plugin.validate({"mode": "interactive_new_terminal", "prompt": ""}, win_matcher))
        # Accept when Session ID OR an existing Project folder is specified.
        self.assertIsNone(plugin.validate({"mode": "exec_resume_headless", "prompt": "Continue", "session_id": "abc-123"}, None))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(plugin.validate({"mode": "exec_resume_headless", "prompt": "Continue", "working_dir": tmp}, None))
            self.assertIsNone(plugin.validate({"mode": "interactive_new_terminal", "prompt": "", "working_dir": tmp}, None))

        self.assertIsNotNone(plugin.validate({"mode": "type_into_selected_window", "prompt": "hi"}, None))
        self.assertIsNone(plugin.validate({"mode": "type_into_selected_window", "prompt": "hi"}, win_matcher))

        # Dynamic target-window hooks and honest target descriptions.
        self.assertFalse(plugin.uses_target_window({"mode": "exec_resume_headless"}))
        self.assertFalse(plugin.uses_target_window({"mode": "interactive_new_terminal"}))
        self.assertTrue(plugin.uses_target_window({"mode": "type_into_selected_window"}))
        self.assertTrue(plugin.has_window_mode())
        self.assertIn("Does NOT send", plugin.get_target_hint({"mode": "exec_resume_headless"}))
        self.assertIn("exact selected window", plugin.get_target_hint({"mode": "type_into_selected_window"}))

        legacy_headless = ScheduledTask(
            name="Legacy Headless",
            action_id="plugin_codex_resume",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            target_window=win_matcher,
            params={"mode": "exec_resume_headless", "prompt": "Continue"},
        )
        self.assertEqual(plugin.describe_target(legacy_headless), "Headless: --last (default folder)")
        self.assertFalse(plugin.acquires_input_lock(legacy_headless))
        sid_task = ScheduledTask(
            name="SID Headless",
            action_id="plugin_codex_resume",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            params={"mode": "exec_resume_headless", "session_id": "01a2be7e-343e-7a23", "prompt": "Continue"},
        )
        self.assertEqual(plugin.describe_target(sid_task), "Headless: session 01a2be7e-343…")
        dir_task = ScheduledTask(
            name="Dir Terminal",
            action_id="plugin_codex_resume",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            params={"mode": "interactive_new_terminal", "working_dir": "D:\\Projects\\MyApp"},
        )
        self.assertEqual(plugin.describe_target(dir_task), "New terminal: --last in MyApp")
        win_task = ScheduledTask(
            name="Typed",
            action_id="plugin_codex_resume",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            target_window=win_matcher,
            params={"mode": "type_into_selected_window", "prompt": "Continue"},
        )
        self.assertEqual(plugin.describe_target(win_task), "WindowsTerminal.exe: Codex 1")
        self.assertTrue(plugin.acquires_input_lock(win_task))

    def test_error_summary_and_codex_failure_details(self) -> None:
        self.assertEqual(strip_ansi("\x1b[31mError:\x1b[0m Boom"), "Error: Boom")
        raw = "Starting...\n\x1b[31mError: Not inside a trusted directory\x1b[0m\nSome trailing info"
        self.assertEqual(summarize_error_output(raw), "Error: Not inside a trusted directory")
        self.assertEqual(summarize_error_output("   \n  "), "")

        import logging

        logger = logging.getLogger("wakeflow.test.codex_err")
        records: list[tuple[int, str]] = []

        class _Cap(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append((record.levelno, record.getMessage()))

        logger.handlers.clear()
        logger.addHandler(_Cap())
        logger.setLevel(logging.INFO)
        ctx = ExecutionContext(MockWindowProvider(), MockInputController(), MockKeepAwakeService(), logger=logger)
        plugin = CodexResumeAction()
        task = ScheduledTask(
            name="Codex fail",
            action_id="plugin_codex_resume",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            params={"mode": "exec_resume_headless", "prompt": "Continue"},
        )
        with patch("plugins.codex_resume_plugin.run_captured_command", return_value=(1, raw, False)):
            res = plugin.execute(task, ctx)
            self.assertFalse(res.success)
            self.assertIn("Not inside a trusted directory", res.message)
            self.assertIn("Not inside a trusted directory", res.output)
            self.assertTrue(any(lvl == logging.ERROR for lvl, _ in records))

        with patch("plugins.codex_resume_plugin.run_captured_command", return_value=(1, "", False)):
            res_empty = plugin.execute(task, ctx)
            self.assertIn("no stdout/stderr output captured", res_empty.message)

    def test_scheduler_persists_last_output(self) -> None:
        class _FailWithOutput(TaskAction):
            action_id = "test_fail_out"
            display_name = "Fail With Output"

            def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
                return TaskExecutionResult(
                    success=False,
                    message="Codex exited with code 1: usage limit reached",
                    output="ERROR: usage limit reached. Try again at 4:15 AM.",
                )

        with tempfile.TemporaryDirectory() as tmp:
            store = JsonTaskStore(Path(tmp))
            registry = ActionRegistry()
            registry.register(_FailWithOutput())
            clock = _ManualClock(datetime(2026, 12, 29, 2, 41, 0))
            sched = SchedulerService(
                store=store,
                action_registry=registry,
                window_provider=MockWindowProvider(),
                input_controller=MockInputController(),
                keep_awake=MockKeepAwakeService(),
                clock=clock,
            )
            t = sched.add_task(ScheduledTask(name="FailOut", action_id="test_fail_out", scheduled_at=clock.now.isoformat(timespec="seconds")))
            sched.tick()
            self._wait_until_not_running(sched, t.id)
            reloaded = store.load_tasks()
            self.assertEqual(reloaded[0].last_output, "ERROR: usage limit reached. Try again at 4:15 AM.")
            # Legacy tasks without last_output still load cleanly.
            legacy = ScheduledTask.from_dict({"name": "Legacy", "action_id": "test_fail_out", "scheduled_at": clock.now.isoformat(timespec="seconds")})
            self.assertEqual(legacy.last_output, "")

    def test_action_ordering_puts_window_automation_first(self) -> None:
        registry = ActionRegistry()
        builtin_ids = register_builtin_actions(registry)
        loader = PluginLoader(ROOT / "plugins", registry, window_provider=CompositeWindowProvider(MockWindowProvider()))
        loaded, errs = loader.load_all(builtin_action_ids=builtin_ids)
        self.assertEqual(errs, {})
        self.assertGreaterEqual(loaded, 2)
        ordered = [a.action_id for a in registry.list_actions()]
        self.assertEqual(ordered[0], "send_text")
        self.assertLess(ordered.index("plugin_codex_resume"), ordered.index("run_command"))

    def test_send_text_action_clipboard_and_enter(self) -> None:
        win_provider = MockWindowProvider()
        input_ctrl = MockInputController(locked=False)
        ctx = ExecutionContext(win_provider, input_ctrl, MockKeepAwakeService(), logger=self._null_logger())
        action = SendTextAction()
        task = ScheduledTask(
            name="Resume",
            action_id="send_text",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            target_window=TargetWindowMatcher.from_window(win_provider.list_windows()[0]),
            params={"text": "continue", "method": "clipboard_ctrl_v", "press_enter": True, "focus_delay_ms": 0},
        )
        res = action.execute(task, ctx)
        self.assertTrue(res.success)
        self.assertEqual(input_ctrl.events[0], ("focus", 1001))
        self.assertEqual(input_ctrl.events[1], ("paste", ("continue", "ctrl+v", True)))
        self.assertEqual(input_ctrl.events[2], ("hotkey", "enter"))

    def test_send_text_refuses_when_locked(self) -> None:
        win_provider = MockWindowProvider()
        input_ctrl = MockInputController(locked=True)
        ctx = ExecutionContext(win_provider, input_ctrl, MockKeepAwakeService(), logger=self._null_logger())
        action = SendTextAction()
        task = ScheduledTask(
            name="Locked",
            action_id="send_text",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            target_window=TargetWindowMatcher.from_window(win_provider.list_windows()[0]),
            params={"text": "hello", "focus_delay_ms": 0},
        )
        res = action.execute(task, ctx)
        self.assertFalse(res.success)
        self.assertTrue(res.retryable)
        self.assertEqual(input_ctrl.events, [])

    def test_send_hotkey_validation_and_exec(self) -> None:
        action = SendHotkeyAction()
        target = TargetWindowMatcher(handle=1001, process_name="WindowsTerminal.exe")
        self.assertIsNotNone(action.validate({"combo": "ctrl+badkey"}, target))
        self.assertIsNone(action.validate({"combo": "ctrl+c"}, target))

    def test_run_command_executes_headless(self) -> None:
        ctx = ExecutionContext(MockWindowProvider(), MockInputController(locked=True), MockKeepAwakeService(), logger=self._null_logger())
        action = RunCommandAction()
        task = ScheduledTask(
            name="Echo",
            action_id="run_command",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            params={"command": "echo wakeflow_ok", "shell": "sh", "timeout_seconds": 5},
        )
        res = action.execute(task, ctx)
        self.assertTrue(res.success)
        self.assertIn("wakeflow_ok", res.output)

    def test_plugin_loader_registers_custom_action_and_real_plugins(self) -> None:
        registry = ActionRegistry()
        builtin_ids = register_builtin_actions(registry)
        composite = CompositeWindowProvider(MockWindowProvider())
        loader = PluginLoader(ROOT / "plugins", registry, window_provider=composite)
        loaded, errors = loader.load_all(builtin_action_ids=builtin_ids)
        self.assertEqual(loaded, 2)
        self.assertEqual(errors, {})
        self.assertIsNotNone(registry.get("plugin_beep_notify"))
        self.assertIsNotNone(registry.get("plugin_codex_resume"))

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            (pdir / "custom_test.py").write_text(
                """
from core.interfaces import TaskAction
from core.models import ActionParam, ParamType, TaskExecutionResult

class CustomAction(TaskAction):
    action_id = "custom_sub"
    display_name = "Custom Subclass"
    def parameters(self):
        return [ActionParam(key="x", label="X", param_type=ParamType.STRING, required=True)]
    def execute(self, task, context):
        return TaskExecutionResult(success=True, message="ok:" + task.params["x"])
""",
                encoding="utf-8",
            )
            custom_loader = PluginLoader(pdir, registry, window_provider=composite)
            count, errs = custom_loader.load_all(builtin_action_ids=builtin_ids)
            self.assertEqual(count, 1)
            self.assertEqual(errs, {})
            self.assertIsNotNone(registry.get("custom_sub"))

    def test_scheduler_retry_on_regex_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonTaskStore(Path(tmp))
            registry = ActionRegistry()
            flaky = _FlakyAction(fail_times=2, message="You hit your usage limit. Try again later.")
            registry.register(flaky)
            clock = _ManualClock(datetime(2026, 12, 22, 4, 20, 0))

            scheduler = SchedulerService(
                store=store,
                action_registry=registry,
                window_provider=MockWindowProvider(),
                input_controller=MockInputController(),
                keep_awake=MockKeepAwakeService(),
                clock=clock,
            )

            task = ScheduledTask(
                name="Codex Retry Test",
                action_id="test_flaky",
                scheduled_at=clock.now.isoformat(timespec="seconds"),
                retry=RetryPolicy(max_attempts=4, delay_seconds=60, retry_on_pattern="usage limit|429"),
            )
            scheduler.add_task(task)

            self.assertEqual(scheduler.tick(), [task.id])
            self._wait_until_not_running(scheduler, task.id)
            t1 = scheduler.get_task(task.id)
            self.assertEqual(t1.status, TaskStatus.RETRYING)  # type: ignore[union-attr]
            self.assertEqual(t1.attempts, 1)  # type: ignore[union-attr]

            clock.advance(30)
            self.assertEqual(scheduler.tick(), [])

            clock.advance(31)
            self.assertEqual(scheduler.tick(), [task.id])
            self._wait_until_not_running(scheduler, task.id)
            self.assertEqual(scheduler.get_task(task.id).status, TaskStatus.RETRYING)  # type: ignore[union-attr]

            clock.advance(61)
            self.assertEqual(scheduler.tick(), [task.id])
            self._wait_until_not_running(scheduler, task.id)
            t3 = scheduler.get_task(task.id)
            self.assertEqual(t3.status, TaskStatus.SUCCEEDED)  # type: ignore[union-attr]
            self.assertEqual(t3.attempts, 3)  # type: ignore[union-attr]

            reloaded = store.load_tasks()
            self.assertEqual(len(reloaded), 1)
            self.assertEqual(reloaded[0].status, TaskStatus.SUCCEEDED)

    def test_scheduler_marks_misfire_outside_grace_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonTaskStore(Path(tmp))
            registry = ActionRegistry()
            register_builtin_actions(registry)
            clock = _ManualClock(datetime(2026, 12, 22, 6, 0, 0))
            scheduler = SchedulerService(
                store=store,
                action_registry=registry,
                window_provider=MockWindowProvider(),
                input_controller=MockInputController(),
                keep_awake=MockKeepAwakeService(),
                clock=clock,
            )
            task = ScheduledTask(
                name="Too Late",
                action_id="run_command",
                scheduled_at=datetime(2026, 12, 22, 4, 20, 0).isoformat(timespec="seconds"),
                params={"command": "echo hi", "shell": "sh"},
                misfire_grace_seconds=600,
            )
            scheduler.add_task(task)
            self.assertEqual(scheduler.tick(), [])
            self.assertEqual(scheduler.get_task(task.id).status, TaskStatus.MISSED)  # type: ignore[union-attr]

    def test_flexible_datetime_parser_and_formatting(self) -> None:
        now = datetime(2026, 12, 23, 2, 10, 0)
        self.assertEqual(parse_flexible_datetime("4:20 am", now=now), datetime(2026, 12, 23, 4, 20, 0))
        self.assertEqual(parse_flexible_datetime("1:30 am", now=now), datetime(2026, 12, 24, 1, 30, 0))
        self.assertEqual(parse_flexible_datetime("16:30", now=now), datetime(2026, 12, 23, 16, 30, 0))
        self.assertEqual(parse_flexible_datetime("tomorrow 4:15pm", now=now), datetime(2026, 12, 24, 16, 15, 0))
        self.assertEqual(parse_flexible_datetime("+90m", now=now), datetime(2026, 12, 23, 3, 40, 0))
        self.assertEqual(parse_flexible_datetime("+1h 15m", now=now), datetime(2026, 12, 23, 3, 25, 0))
        self.assertEqual(parse_flexible_datetime("2026-12-25 06:00:30", now=now), datetime(2026, 12, 25, 6, 0, 30))
        with self.assertRaises(ValueError):
            parse_flexible_datetime("not a time", now=now)

        self.assertIn("04:20 AM", format_friendly_datetime(datetime(2026, 12, 23, 4, 20, 0)))
        self.assertEqual(format_countdown(datetime(2026, 12, 23, 4, 20, 0), now=now), ("in 2h 10m", False))
        self.assertEqual(format_countdown(datetime(2026, 12, 23, 2, 5, 0), now=now), ("5m ago", True))

    def test_clock_dial_vector_math(self) -> None:
        self.assertEqual(clock_vector_to_hour12(0, -100), 12)
        self.assertEqual(clock_vector_to_hour12(100, 0), 3)
        self.assertEqual(clock_vector_to_hour12(0, 100), 6)
        self.assertEqual(clock_vector_to_hour12(-100, 0), 9)
        self.assertEqual(clock_vector_to_minute(0, -100), 0)
        self.assertEqual(clock_vector_to_minute(100, 0), 15)
        self.assertEqual(clock_vector_to_minute(0, 100), 30)
        self.assertEqual(clock_vector_to_minute(-100, 0), 45)

    def test_action_param_conditional_visibility_and_labels(self) -> None:
        param = ActionParam(
            key="sandbox",
            label="Sandbox",
            param_type=ParamType.CHOICE,
            choices=("read-only", "workspace-write"),
            choice_labels={"read-only": "Read Only"},
            visible_when={"mode": ("exec_resume_headless",)},
        )
        self.assertEqual(param.label_for_choice("read-only"), "Read Only")
        self.assertEqual(param.label_for_choice("workspace-write"), "workspace-write")
        self.assertTrue(param.is_visible_for({"mode": "exec_resume_headless"}))
        self.assertFalse(param.is_visible_for({"mode": "interactive_new_terminal"}))

    def test_logging_preloads_existing_log_file(self) -> None:
        from core.logging_setup import configure_logging

        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs"
            log_dir.mkdir(parents=True)
            log_file = log_dir / "wakeflow.log"
            log_file.write_text(
                "2026-12-23 09:30:55 [INFO] wakeflow.scheduler: Task 'Old Task' succeeded.\n"
                "2026-12-23 09:31:00 [ERROR] wakeflow.scheduler: Sample error line.\n",
                encoding="utf-8",
            )
            _logger, mem = configure_logging(log_dir)
            _ver, records = mem.snapshot()
            self.assertEqual(len(records), 2)
            self.assertIn("Old Task", records[0])
            mem.clear()
            self.assertEqual(mem.snapshot()[1], [])
            self.assertEqual(mem.load_from_file(), 2)

    def test_send_text_blocks_uipi_elevated_window(self) -> None:
        win_provider = MockWindowProvider()
        input_ctrl = MockInputController(locked=False, elevated_blocked=True)
        ctx = ExecutionContext(win_provider, input_ctrl, MockKeepAwakeService(), logger=self._null_logger())
        action = SendTextAction()
        task = ScheduledTask(
            name="Elevated Target",
            action_id="send_text",
            scheduled_at=datetime.now().isoformat(timespec="seconds"),
            target_window=TargetWindowMatcher.from_window(win_provider.list_windows()[0]),
            params={"text": "codex resume", "focus_delay_ms": 0},
        )
        res = action.execute(task, ctx)
        self.assertFalse(res.success)
        self.assertFalse(res.retryable)
        self.assertIn("Administrator", res.message)
        self.assertEqual(input_ctrl.events, [])

    def test_scheduler_cancel_all_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonTaskStore(Path(tmp))
            registry = ActionRegistry()
            register_builtin_actions(registry)
            clock = _ManualClock(datetime(2026, 12, 23, 18, 0, 0))
            sched = SchedulerService(store, registry, MockWindowProvider(), MockInputController(), MockKeepAwakeService(), clock=clock)

            t1 = sched.add_task(
                ScheduledTask(
                    name="Pending 1",
                    action_id="run_command",
                    scheduled_at=(clock.now + timedelta(minutes=10)).isoformat(timespec="seconds"),
                    params={"command": "echo 1", "shell": "sh"},
                )
            )
            t2 = sched.add_task(
                ScheduledTask(
                    name="Pending 2",
                    action_id="run_command",
                    scheduled_at=(clock.now + timedelta(minutes=20)).isoformat(timespec="seconds"),
                    params={"command": "echo 2", "shell": "sh"},
                )
            )
            self.assertEqual(sched.cancel_all_active(), 2)
            self.assertEqual(sched.get_task(t1.id).status, TaskStatus.CANCELLED)  # type: ignore[union-attr]
            self.assertEqual(sched.get_task(t2.id).status, TaskStatus.CANCELLED)  # type: ignore[union-attr]
            self.assertEqual(sched.cancel_all_active(), 0)

    def test_scheduler_find_duplicate_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonTaskStore(Path(tmp))
            registry = ActionRegistry()
            register_builtin_actions(registry)
            clock = _ManualClock(datetime(2026, 12, 24, 3, 0, 0))
            sched = SchedulerService(store, registry, MockWindowProvider(), MockInputController(), MockKeepAwakeService(), clock=clock)
            target = TargetWindowMatcher(handle=1001, process_name="Antigravity.exe", title_contains="IPO")
            base = ScheduledTask(
                name="Send okay",
                action_id="send_text",
                scheduled_at=datetime(2026, 12, 24, 3, 2, 56).isoformat(timespec="seconds"),
                target_window=target,
                params={"text": "okay", "method": "clipboard_ctrl_v", "press_enter": True},
            )
            sched.add_task(base)

            dup = ScheduledTask.from_dict(base.to_dict())
            dup.id = "different-id"
            self.assertIsNotNone(sched.find_duplicate_pending(dup))

            diff_time = ScheduledTask.from_dict(dup.to_dict())
            diff_time.scheduled_at = datetime(2026, 12, 24, 3, 3, 0).isoformat(timespec="seconds")
            diff_time.next_run_at = diff_time.scheduled_at
            self.assertIsNone(sched.find_duplicate_pending(diff_time))

            diff_text = ScheduledTask.from_dict(dup.to_dict())
            diff_text.params = {"text": "different", "method": "clipboard_ctrl_v", "press_enter": True}
            self.assertIsNone(sched.find_duplicate_pending(diff_text))

            sched.cancel_task(base.id)
            self.assertIsNone(sched.find_duplicate_pending(dup))

    def test_scheduler_serializes_desktop_input_tasks(self) -> None:
        events: list[str] = []
        guard = threading.Lock()
        active_overlap = {"count": 0, "max": 0}

        class _SerialWindowAction(TaskAction):
            action_id = "test_serial_gui"
            display_name = "Serial GUI"
            requires_window = True

            def execute(self, task: ScheduledTask, context: ExecutionContext) -> TaskExecutionResult:
                with guard:
                    active_overlap["count"] += 1
                    active_overlap["max"] = max(active_overlap["max"], active_overlap["count"])
                    events.append(f"start:{task.name}")
                time.sleep(0.08)
                with guard:
                    events.append(f"end:{task.name}")
                    active_overlap["count"] -= 1
                return TaskExecutionResult(success=True, message="ok")

        with tempfile.TemporaryDirectory() as tmp:
            store = JsonTaskStore(Path(tmp))
            registry = ActionRegistry()
            registry.register(_SerialWindowAction())
            clock = _ManualClock(datetime(2026, 12, 24, 3, 2, 56))
            sched = SchedulerService(store, registry, MockWindowProvider(), MockInputController(), MockKeepAwakeService(), clock=clock)
            target = TargetWindowMatcher(handle=1001, process_name="Antigravity.exe", title_contains="IPO")
            t1 = sched.add_task(ScheduledTask(name="A", action_id="test_serial_gui", scheduled_at=clock.now.isoformat(timespec="seconds"), target_window=target))
            t2 = sched.add_task(ScheduledTask(name="B", action_id="test_serial_gui", scheduled_at=clock.now.isoformat(timespec="seconds"), target_window=target))

            dispatched = sched.tick()
            self.assertEqual(len(dispatched), 2)
            self._wait_until_not_running(sched, t1.id)
            self._wait_until_not_running(sched, t2.id)
            self.assertEqual(active_overlap["max"], 1)
            self.assertEqual(len(events), 4)
            # First task must finish completely before the second begins.
            self.assertEqual(events[0].split(":")[1], events[1].split(":")[1])
            self.assertEqual(events[2].split(":")[1], events[3].split(":")[1])

    @staticmethod
    def _wait_until_not_running(scheduler: SchedulerService, task_id: str, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            t = scheduler.get_task(task_id)
            if t is not None and t.status != TaskStatus.RUNNING:
                return
            time.sleep(0.02)
        raise AssertionError(f"Task {task_id} stayed RUNNING past {timeout}s.")

    @staticmethod
    def _null_logger():
        import logging

        logger = logging.getLogger("wakeflow.test")
        logger.handlers.clear()
        logger.addHandler(logging.NullHandler())
        return logger


if __name__ == "__main__":
    unittest.main()
