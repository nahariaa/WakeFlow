"""Domain models shared across the scheduler, plugins, platform backends, and UI."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
import uuid


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    RETRYING = "retrying"
    CANCELLED = "cancelled"
    MISSED = "missed"


class ParamType(str, Enum):
    STRING = "string"
    TEXT = "text"
    INT = "int"
    BOOL = "bool"
    CHOICE = "choice"
    PATH = "path"


@dataclass(frozen=True)
class ActionParam:
    """Declares a configurable field so the GUI can auto-generate forms for any plugin."""

    key: str
    label: str
    param_type: ParamType = ParamType.STRING
    default: Any = ""
    required: bool = False
    description: str = ""
    choices: tuple[str, ...] = ()
    choice_labels: dict[str, str] = field(default_factory=dict)
    visible_when: dict[str, tuple[str, ...]] = field(default_factory=dict)
    min_value: Optional[int] = None
    max_value: Optional[int] = None

    def label_for_choice(self, value: str) -> str:
        return self.choice_labels.get(value, value)

    def is_visible_for(self, current_values: dict[str, Any]) -> bool:
        for dep_key, allowed in self.visible_when.items():
            if str(current_values.get(dep_key, "")) not in allowed:
                return False
        return True


@dataclass(frozen=True)
class WindowInfo:
    """Snapshot of a top-level OS window (or virtual target exposed by a provider plugin)."""

    handle: int
    title: str
    process_id: int
    process_name: str
    executable_path: str = ""
    class_name: str = ""
    is_minimized: bool = False
    provider: str = "win32"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def display_label(self) -> str:
        state = " [minimized]" if self.is_minimized else ""
        return f"{self.process_name} — {self.title}{state}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WindowInfo":
        return cls(
            handle=int(data.get("handle", 0)),
            title=str(data.get("title", "")),
            process_id=int(data.get("process_id", 0)),
            process_name=str(data.get("process_name", "")),
            executable_path=str(data.get("executable_path", "")),
            class_name=str(data.get("class_name", "")),
            is_minimized=bool(data.get("is_minimized", False)),
            provider=str(data.get("provider", "win32")),
            metadata=dict(data.get("metadata", {})),
        )


@dataclass(frozen=True)
class TargetWindowMatcher:
    """Identifies a target window directly by HWND with safe fallback matching."""

    handle: int = 0
    process_name: str = ""
    title_contains: str = ""
    class_name: str = ""
    provider: str = "win32"
    allow_fallback_match: bool = True

    @classmethod
    def from_window(cls, win: WindowInfo) -> "TargetWindowMatcher":
        return cls(
            handle=win.handle,
            process_name=win.process_name,
            title_contains=win.title,
            class_name=win.class_name,
            provider=win.provider,
            allow_fallback_match=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> Optional["TargetWindowMatcher"]:
        if not data:
            return None
        return cls(
            handle=int(data.get("handle", 0)),
            process_name=str(data.get("process_name", "")),
            title_contains=str(data.get("title_contains", "")),
            class_name=str(data.get("class_name", "")),
            provider=str(data.get("provider", "win32")),
            allow_fallback_match=bool(data.get("allow_fallback_match", True)),
        )


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 1
    delay_seconds: int = 60
    retry_on_pattern: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> "RetryPolicy":
        if not data:
            return cls()
        return cls(
            max_attempts=max(1, int(data.get("max_attempts", 1))),
            delay_seconds=max(1, int(data.get("delay_seconds", 60))),
            retry_on_pattern=str(data.get("retry_on_pattern", "")),
        )


@dataclass
class TaskExecutionResult:
    success: bool
    message: str
    output: str = ""
    retryable: bool = False
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


@dataclass
class ScheduledTask:
    name: str
    action_id: str
    scheduled_at: str  # Local ISO-8601 timestamp (YYYY-MM-DDTHH:MM:SS)
    params: dict[str, Any] = field(default_factory=dict)
    target_window: Optional[TargetWindowMatcher] = None
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    enabled: bool = True
    keep_awake_until_done: bool = True
    misfire_grace_seconds: int = 1800  # Execute up to 30 min late if woken from brief stall
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    next_run_at: str = ""
    last_message: str = ""
    last_output: str = ""
    last_run_at: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def __post_init__(self) -> None:
        if not self.next_run_at:
            self.next_run_at = self.scheduled_at

    def effective_run_time(self) -> datetime:
        return datetime.fromisoformat(self.next_run_at or self.scheduled_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "action_id": self.action_id,
            "scheduled_at": self.scheduled_at,
            "next_run_at": self.next_run_at,
            "params": self.params,
            "target_window": self.target_window.to_dict() if self.target_window else None,
            "retry": self.retry.to_dict(),
            "enabled": self.enabled,
            "keep_awake_until_done": self.keep_awake_until_done,
            "misfire_grace_seconds": self.misfire_grace_seconds,
            "status": self.status.value,
            "attempts": self.attempts,
            "last_message": self.last_message,
            "last_output": self.last_output,
            "last_run_at": self.last_run_at,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScheduledTask":
        raw_status = str(data.get("status", TaskStatus.PENDING.value))
        try:
            status = TaskStatus(raw_status)
        except ValueError:
            status = TaskStatus.PENDING

        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            name=str(data.get("name", "Untitled Task")),
            action_id=str(data.get("action_id", "")),
            scheduled_at=str(data.get("scheduled_at", "")),
            next_run_at=str(data.get("next_run_at", "")),
            params=dict(data.get("params", {})),
            target_window=TargetWindowMatcher.from_dict(data.get("target_window")),
            retry=RetryPolicy.from_dict(data.get("retry")),
            enabled=bool(data.get("enabled", True)),
            keep_awake_until_done=bool(data.get("keep_awake_until_done", True)),
            misfire_grace_seconds=int(data.get("misfire_grace_seconds", 1800)),
            status=status,
            attempts=int(data.get("attempts", 0)),
            last_message=str(data.get("last_message", "")),
            last_output=str(data.get("last_output", "")),
            last_run_at=str(data.get("last_run_at", "")),
            created_at=str(
                data.get("created_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")
            ),
        )
