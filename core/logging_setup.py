"""Rotating file logger plus an in-memory ring buffer preloaded from disk for Live Logs."""

from __future__ import annotations

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from typing import Optional


class MemoryLogHandler(logging.Handler):
    """Stores recent formatted log records for fast polling by the UI thread."""

    def __init__(self, max_records: int = 600, log_file: Optional[Path] = None) -> None:
        super().__init__()
        self._max_records = max_records
        self._log_file = log_file
        self._records: deque[str] = deque(maxlen=max_records)
        self._lock = threading.Lock()
        self._version = 0

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        with self._lock:
            self._records.append(msg)
            self._version += 1

    def load_from_file(self, path: Optional[Path] = None) -> int:
        """Load the most recent lines from the persisted log file into the live view."""
        target = path or self._log_file
        if target is None or not target.exists():
            return 0
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return 0
        lines = [ln for ln in text.splitlines() if ln.strip()]
        tail = lines[-self._max_records :]
        with self._lock:
            self._records.clear()
            self._records.extend(tail)
            self._version += 1
        return len(tail)

    def snapshot(self) -> tuple[int, list[str]]:
        with self._lock:
            return self._version, list(self._records)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            self._version += 1


def configure_logging(log_dir: Path) -> tuple[logging.Logger, MemoryLogHandler]:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "wakeflow.log"

    logger = logging.getLogger("wakeflow")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")

    mem_handler = MemoryLogHandler(max_records=600, log_file=log_file)
    mem_handler.setFormatter(fmt)
    # Preload previous session logs so Live Logs isn't blank after restarting WakeFlow.
    mem_handler.load_from_file(log_file)

    file_handler = RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)

    logger.addHandler(file_handler)
    logger.addHandler(mem_handler)

    return logger, mem_handler
