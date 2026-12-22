"""Atomic JSON persistence for tasks and application settings."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from core.interfaces import TaskStore
from core.models import ScheduledTask


class JsonTaskStore(TaskStore):
    """Stores tasks and settings as UTF-8 JSON using atomic replace to avoid corruption."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.tasks_file = data_dir / "tasks.json"
        self.settings_file = data_dir / "settings.json"
        self._lock = threading.RLock()
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _atomic_write_json(self, path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        content = json.dumps(payload, indent=2, ensure_ascii=False)
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)

    def load_tasks(self) -> list[ScheduledTask]:
        with self._lock:
            if not self.tasks_file.exists():
                return []
            try:
                raw = json.loads(self.tasks_file.read_text(encoding="utf-8"))
                if not isinstance(raw, list):
                    return []
                return [ScheduledTask.from_dict(item) for item in raw if isinstance(item, dict)]
            except Exception:
                return []

    def save_tasks(self, tasks: list[ScheduledTask]) -> None:
        with self._lock:
            self._atomic_write_json(self.tasks_file, [t.to_dict() for t in tasks])

    def load_settings(self) -> dict[str, Any]:
        with self._lock:
            if not self.settings_file.exists():
                return {}
            try:
                raw = json.loads(self.settings_file.read_text(encoding="utf-8"))
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

    def save_settings(self, settings: dict[str, Any]) -> None:
        with self._lock:
            self._atomic_write_json(self.settings_file, settings)
