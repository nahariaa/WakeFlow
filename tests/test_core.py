"""Comprehensive unit tests covering models, registries, plugin loader, store, scheduler, actions, and Win32 ABI."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import ctypes
import sys
import tempfile
import threading
import time
import unittest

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

    def test_window_fallback_resolution(self) -> None:
        provider = MockWindowProvider(
            [
                WindowInfo(handle=2001, title="Project Alpha - Windows PowerShell", process_id=11, process_name="WindowsTerminal.exe", class_name="CASCADIA_HOSTING_WINDOW_CLASS"),
                WindowInfo(handle=2002, title="Inbox - Google Chrome", process_id=12, process_name="chrome.exe", class_name="Chrome_WidgetWin_1"),
            ]
        )
        # Old handle 9999 disappeared, should match by process + title substring.
        matcher = TargetWindowMatcher(
            handle=9999,
            process_name="WindowsTerminal.exe",
            title_contains="PowerShell",
            class_name="CASCADIA_HOSTING_WINDOW_CLASS",
            allow_fallback_match=True,
        )
        resolved = provider.resolve(matcher)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.handle, 2001)  # type: ignore[union-attr]

        # When fallback disabled, stale handle returns None.
        strict_matcher = TargetWindowMatcher(handle=9999, process_name="WindowsTerminal.exe", allow_fallback_match=False)
        self.assertIsNone(provider.resolve(strict_matcher))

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

    def test_plugin_loader_registers_custom_action_and_real_example(self) -> None:
        registry = ActionRegistry()
        builtin_ids = register_builtin_actions(registry)
        composite = CompositeWindowProvider(MockWindowProvider())
        loader = PluginLoader(ROOT / "plugins", registry, window_provider=composite)
        loaded, errors = loader.load_all(builtin_action_ids=builtin_ids)
        self.assertGreaterEqual(loaded, 1)
        self.assertEqual(errors, {})
        self.assertIsNotNone(registry.get("plugin_beep_notify"))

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

            # Attempt 1 -> fail & schedule retry +60s
            self.assertEqual(scheduler.tick(), [task.id])
            self._wait_until_not_running(scheduler, task.id)
            t1 = scheduler.get_task(task.id)
            self.assertEqual(t1.status, TaskStatus.RETRYING)  # type: ignore[union-attr]
            self.assertEqual(t1.attempts, 1)  # type: ignore[union-attr]

            # Too early -> no dispatch
            clock.advance(30)
            self.assertEqual(scheduler.tick(), [])

            # Attempt 2 -> fail & retry +60s
            clock.advance(31)
            self.assertEqual(scheduler.tick(), [task.id])
            self._wait_until_not_running(scheduler, task.id)
            self.assertEqual(scheduler.get_task(task.id).status, TaskStatus.RETRYING)  # type: ignore[union-attr]

            # Attempt 3 -> succeed
            clock.advance(61)
            self.assertEqual(scheduler.tick(), [task.id])
            self._wait_until_not_running(scheduler, task.id)
            t3 = scheduler.get_task(task.id)
            self.assertEqual(t3.status, TaskStatus.SUCCEEDED)  # type: ignore[union-attr]
            self.assertEqual(t3.attempts, 3)  # type: ignore[union-attr]

            # Verify persisted cleanly to disk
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
