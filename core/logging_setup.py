"""Rotating file logger plus an in-memory ring buffer for live display in the GUI."""

from __future__ import annotations

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading


class MemoryLogHandler(logging.Handler):
    """Stores recent formatted log records for fast polling by the UI thread."""

    def __init__(self, max_records: int = 500) -> None:
        super().__init__()
        self._records: deque[str] = deque(maxlen=max_records)
        self._lock = threading.Lock()
        self._version = 0

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        with self._lock:
            self._records.append(msg)
            self._version += 1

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

    file_handler = RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    mem_handler = MemoryLogHandler(max_records=600)
    mem_handler.setFormatter(fmt)
    logger.addHandler(mem_handler)

    return logger, mem_handler
