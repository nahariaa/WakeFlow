"""Drift-safe background scheduler with persistence, retries, misfire handling, and task cancellation."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import re
import threading
from typing import Callable, Optional

from core.interfaces import (
    ExecutionContext,
    InputController,
    KeepAwakeService,
    TaskStore,
    WindowProvider,
)
from core.models import ScheduledTask, TaskExecutionResult, TaskStatus
from core.registry import ActionRegistry


TaskChangeCallback = Callable[[list[ScheduledTask]], None]


class SchedulerService:
    """Monitors scheduled tasks and dispatches their registered TaskAction in worker threads."""

    def __init__(
        self,
        store: TaskStore,
        action_registry: ActionRegistry,
        window_provider: WindowProvider,
        input_controller: InputController,
        keep_awake: KeepAwakeService,
        logger: Optional[logging.Logger] = None,
        clock: Callable[[], datetime] = datetime.now,
        poll_interval_seconds: float = 0.5,
    ) -> None:
        self.store = store
        self.action_registry = action_registry
        self.window_provider = window_provider
        self.input_controller = input_controller
        self.keep_awake = keep_awake
        self.logger = logger or logging.getLogger("wakeflow.scheduler")
        self._clock = clock
        self._poll_interval = max(0.1, float(poll_interval_seconds))

        self._lock = threading.RLock()
        self._gui_input_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cancel_flags: dict[str, threading.Event] = {}
        self._tasks: list[ScheduledTask] = []
        self._callbacks: list[TaskChangeCallback] = []
        self._load_initial_tasks()

    def _load_initial_tasks(self) -> None:
        loaded = self.store.load_tasks()
        for task in loaded:
            # A task persisted as RUNNING means the app closed mid-run; move to FAILED safely
            # rather than silently duplicating side effects on restart.
            if task.status == TaskStatus.RUNNING:
                task.status = TaskStatus.FAILED
                task.last_message = "Interrupted when application closed before completion."
        self._tasks = loaded
        if loaded:
            self.store.save_tasks(self._tasks)

    def subscribe(self, callback: TaskChangeCallback) -> None:
        with self._lock:
            self._callbacks.append(callback)

    def _notify(self) -> None:
        with self._lock:
            snapshot = [ScheduledTask.from_dict(t.to_dict()) for t in self._tasks]
            callbacks = list(self._callbacks)
        for cb in callbacks:
            try:
                cb(snapshot)
            except Exception:
                self.logger.exception("Task change callback failed.")

    def _persist_locked(self) -> None:
        self.store.save_tasks(self._tasks)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="WakeFlowScheduler", daemon=True)
            self._thread.start()
        self.logger.info("Scheduler started (poll=%.2fs).", self._poll_interval)

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        with self._lock:
            for evt in self._cancel_flags.values():
                evt.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        self.logger.info("Scheduler stopped.")

    def list_tasks(self) -> list[ScheduledTask]:
        with self._lock:
            return [ScheduledTask.from_dict(t.to_dict()) for t in self._tasks]

    def get_task(self, task_id: str) -> Optional[ScheduledTask]:
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    return ScheduledTask.from_dict(t.to_dict())
        return None

    def find_duplicate_pending(self, candidate: ScheduledTask) -> Optional[ScheduledTask]:
        """Return an existing active task with identical action, target, params, and scheduled second."""
        cand_time = candidate.effective_run_time().replace(microsecond=0)
        cand_target = (
            (
                candidate.target_window.handle,
                candidate.target_window.process_name.lower(),
                candidate.target_window.title_contains.lower(),
            )
            if candidate.target_window
            else None
        )
        with self._lock:
            for existing in self._tasks:
                if not existing.enabled or existing.status not in (
                    TaskStatus.PENDING,
                    TaskStatus.RETRYING,
                    TaskStatus.RUNNING,
                ):
                    continue
                if existing.action_id != candidate.action_id:
                    continue
                if existing.params != candidate.params:
                    continue
                ex_target = (
                    (
                        existing.target_window.handle,
                        existing.target_window.process_name.lower(),
                        existing.target_window.title_contains.lower(),
                    )
                    if existing.target_window
                    else None
                )
                if ex_target != cand_target:
                    continue
                if existing.effective_run_time().replace(microsecond=0) == cand_time:
                    return ScheduledTask.from_dict(existing.to_dict())
        return None

    def add_task(self, task: ScheduledTask) -> ScheduledTask:
        action = self.action_registry.get(task.action_id)
        if action is None:
            raise ValueError(f"Unknown action_id: {task.action_id}")
        err = action.validate(task.params, task.target_window)
        if err:
            raise ValueError(err)
        # Validate timestamp parses cleanly.
        _ = task.effective_run_time()

        with self._lock:
            self._tasks.append(task)
            self._persist_locked()
        self.logger.info("Scheduled task '%s' (%s) for %s.", task.name, task.action_id, task.next_run_at)
        self._notify()
        return ScheduledTask.from_dict(task.to_dict())

    def remove_task(self, task_id: str) -> bool:
        with self._lock:
            cancel_evt = self._cancel_flags.get(task_id)
            if cancel_evt:
                cancel_evt.set()
            before = len(self._tasks)
            self._tasks = [t for t in self._tasks if t.id != task_id]
            removed = len(self._tasks) < before
            if removed:
                self._persist_locked()
        if removed:
            self.logger.info("Removed task %s.", task_id)
            self._notify()
        return removed

    def cancel_task(self, task_id: str) -> bool:
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    t.enabled = False
                    t.status = TaskStatus.CANCELLED
                    t.last_message = "Cancelled by user."
                    evt = self._cancel_flags.get(task_id)
                    if evt:
                        evt.set()
                    self._persist_locked()
                    self.logger.info("Cancelled task '%s' (%s).", t.name, t.id)
                    break
            else:
                return False
        self._notify()
        return True

    def cancel_all_active(self) -> int:
        """Cancel every pending, retrying, or running task."""
        count = 0
        with self._lock:
            for t in self._tasks:
                if t.status in (TaskStatus.PENDING, TaskStatus.RETRYING, TaskStatus.RUNNING):
                    t.enabled = False
                    t.status = TaskStatus.CANCELLED
                    t.last_message = "Stopped by user."
                    evt = self._cancel_flags.get(t.id)
                    if evt:
                        evt.set()
                    count += 1
                    self.logger.info("Stopped active task '%s' (%s).", t.name, t.id)
            if count:
                self._persist_locked()
        if count:
            self._notify()
        return count

    def run_now(self, task_id: str, delay_seconds: int = 0) -> bool:
        """Trigger a task immediately (or after a short countdown) for quick verification."""
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    if t.status == TaskStatus.RUNNING:
                        return False
                    t.enabled = True
                    t.status = TaskStatus.PENDING
                    t.attempts = 0
                    t.next_run_at = (self._clock() + timedelta(seconds=max(0, delay_seconds))).isoformat(
                        timespec="seconds"
                    )
                    t.last_message = (
                        f"Triggered test run ({delay_seconds}s delay)."
                        if delay_seconds > 0
                        else "Triggered manual run."
                    )
                    self._persist_locked()
                    break
            else:
                return False
        self._notify()
        return True

    def next_upcoming_task(self) -> Optional[tuple[ScheduledTask, timedelta]]:
        now = self._clock()
        best: Optional[tuple[ScheduledTask, timedelta]] = None
        with self._lock:
            for t in self._tasks:
                if not t.enabled or t.status not in (TaskStatus.PENDING, TaskStatus.RETRYING):
                    continue
                delta = t.effective_run_time() - now
                if best is None or delta < best[1]:
                    best = (ScheduledTask.from_dict(t.to_dict()), delta)
        return best

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.tick()
            self._stop_event.wait(self._poll_interval)

    def tick(self) -> list[str]:
        """Evaluate due tasks once. Public so unit tests can drive scheduling deterministically."""
        now = self._clock()
        to_dispatch: list[str] = []
        changed = False

        with self._lock:
            for task in self._tasks:
                if not task.enabled or task.status not in (TaskStatus.PENDING, TaskStatus.RETRYING):
                    continue
                due_at = task.effective_run_time()
                if now < due_at:
                    continue

                overdue_seconds = (now - due_at).total_seconds()
                if task.misfire_grace_seconds > 0 and overdue_seconds > task.misfire_grace_seconds:
                    task.status = TaskStatus.MISSED
                    task.enabled = False
                    task.last_message = (
                        f"Missed schedule by {int(overdue_seconds)}s (exceeded grace window "
                        f"{task.misfire_grace_seconds}s)."
                    )
                    changed = True
                    self.logger.warning("Task '%s' missed schedule by %ds.", task.name, int(overdue_seconds))
                    continue

                task.status = TaskStatus.RUNNING
                task.attempts += 1
                task.last_run_at = now.isoformat(timespec="seconds")
                cancel_evt = threading.Event()
                self._cancel_flags[task.id] = cancel_evt
                to_dispatch.append(task.id)
                changed = True

            if changed:
                self._persist_locked()

        if changed:
            self._notify()

        for task_id in to_dispatch:
            worker = threading.Thread(
                target=self._execute_task_worker,
                args=(task_id,),
                name=f"TaskExec-{task_id}",
                daemon=True,
            )
            worker.start()

        return to_dispatch

    def _execute_task_worker(self, task_id: str) -> None:
        with self._lock:
            task_ref = next((t for t in self._tasks if t.id == task_id), None)
            if task_ref is None:
                return
            task_copy = ScheduledTask.from_dict(task_ref.to_dict())
            cancel_evt = self._cancel_flags.get(task_id, threading.Event())

        action = self.action_registry.get(task_copy.action_id)
        if action is None:
            result = TaskExecutionResult(
                success=False,
                message=f"Action plugin '{task_copy.action_id}' is not loaded.",
                retryable=False,
            )
        else:
            context = ExecutionContext(
                window_provider=self.window_provider,
                input_controller=self.input_controller,
                keep_awake=self.keep_awake,
                logger=self.logger.getChild(task_copy.action_id),
                cancel_check=cancel_evt.is_set,
            )
            self.logger.info(
                "Executing task '%s' (attempt %d/%d) using %s.",
                task_copy.name,
                task_copy.attempts,
                task_copy.retry.max_attempts,
                task_copy.action_id,
            )
            try:
                if action.acquires_input_lock(task_copy):
                    if not self._gui_input_lock.acquire(blocking=False):
                        self.logger.info(
                            "Task '%s' waiting for active desktop-input task to finish.",
                            task_copy.name,
                        )
                        self._gui_input_lock.acquire()
                    try:
                        if cancel_evt.is_set():
                            result = TaskExecutionResult(
                                success=False,
                                message="Cancelled while waiting for desktop input lock.",
                            )
                        else:
                            result = action.execute(task_copy, context)
                    finally:
                        self._gui_input_lock.release()
                else:
                    result = action.execute(task_copy, context)
            except Exception as exc:
                self.logger.exception("Unhandled error executing task '%s': %s", task_copy.name, exc)
                result = TaskExecutionResult(success=False, message=f"Unhandled error: {exc}", retryable=False)

        self._finalize_attempt(task_id, result, cancel_evt.is_set())

    def _should_retry(self, task: ScheduledTask, result: TaskExecutionResult) -> bool:
        if result.success or task.attempts >= task.retry.max_attempts:
            return False
        if task.retry.retry_on_pattern:
            haystack = f"{result.message}\n{result.output}"
            try:
                return re.search(task.retry.retry_on_pattern, haystack, re.IGNORECASE) is not None
            except re.error:
                self.logger.warning("Invalid retry regex on task '%s': %s", task.name, task.retry.retry_on_pattern)
                return result.retryable
        return result.retryable

    def _finalize_attempt(self, task_id: str, result: TaskExecutionResult, was_cancelled: bool) -> None:
        with self._lock:
            self._cancel_flags.pop(task_id, None)
            task = next((t for t in self._tasks if t.id == task_id), None)
            if task is None:
                return

            task.last_output = (result.output or "")[-4000:]

            if was_cancelled:
                task.status = TaskStatus.CANCELLED
                task.enabled = False
                task.last_message = "Cancelled while running."
            elif result.success:
                task.status = TaskStatus.SUCCEEDED
                task.enabled = False
                task.last_message = result.message or "Completed successfully."
                self.logger.info("Task '%s' succeeded: %s", task.name, task.last_message)
            elif self._should_retry(task, result):
                next_dt = self._clock() + timedelta(seconds=task.retry.delay_seconds)
                task.status = TaskStatus.RETRYING
                task.next_run_at = next_dt.isoformat(timespec="seconds")
                task.last_message = (
                    f"Attempt {task.attempts}/{task.retry.max_attempts} failed ({result.message}); "
                    f"retrying at {next_dt.strftime('%H:%M:%S')}."
                )
                self.logger.warning("Task '%s': %s", task.name, task.last_message)
            else:
                task.status = TaskStatus.FAILED
                task.enabled = False
                task.last_message = result.message or "Failed."
                self.logger.error("Task '%s' failed: %s", task.name, task.last_message)

            self._persist_locked()
        self._notify()
