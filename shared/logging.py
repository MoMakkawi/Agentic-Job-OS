"""Standard structured logging for Agentic Job OS (console + JSONL file for future UI/Dashboard)."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

DEFAULT_LOG_PATH = Path("data/logs/pipeline.jsonl")
_ROOT_LOGGER_NAME = "jobos"


def _resolve_default_log_path() -> Optional[Path]:
    env_path = os.getenv("JOBOS_LOG_FILE")
    if env_path is not None:
        return Path(env_path) if env_path.strip() else None
    return DEFAULT_LOG_PATH


class _ConsoleFormatter(logging.Formatter):
    """Human-readable, dashboard-friendly console log line."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        layer = record.name.split(".", 1)[1] if "." in record.name else record.name
        level = record.levelname[:5]
        return f"{ts} | {level:<5} | {layer:<11} | {record.getMessage()}"


class _DynamicStdoutHandler(logging.Handler):
    """Writes to the current `sys.stdout` on every emit (safe for pytest capsys)."""

    def __init__(self, level: int = logging.INFO) -> None:
        super().__init__(level=level)
        self.setFormatter(_ConsoleFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            stream = sys.stdout
            if stream is None:
                return
            stream.write(msg + "\n")
            stream.flush()
        except Exception:
            self.handleError(record)


class _JsonlFileHandler(logging.Handler):
    """Appends structured JSONL events to disk (one event per line, Windows-lock safe)."""

    def __init__(self, log_path: Path, level: int = logging.INFO) -> None:
        super().__init__(level=level)
        self.log_path = log_path
        self._lock = threading.Lock()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            layer = record.name.split(".", 1)[1] if "." in record.name else record.name
            payload: dict[str, Any] = {
                "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="seconds"),
                "level": record.levelname,
                "layer": layer,
                "message": record.getMessage(),
            }
            extra = getattr(record, "event_data", None)
            if isinstance(extra, dict) and extra:
                payload["data"] = extra
            line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
            with self._lock:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
        except Exception:
            self.handleError(record)


def configure_logging(
    level: Optional[str | int] = None,
    log_file: Optional[str | Path] = "__DEFAULT__",
) -> logging.Logger:
    """Idempotently configure the `jobos` logger with console + optional JSONL output."""
    if level is None:
        level_name = (os.getenv("JOBOS_LOG_LEVEL") or "INFO").strip().upper()
        resolved_level = getattr(logging, level_name, logging.INFO)
    elif isinstance(level, str):
        resolved_level = getattr(logging, level.strip().upper(), logging.INFO)
    else:
        resolved_level = int(level)

    root = logging.getLogger(_ROOT_LOGGER_NAME)
    root.setLevel(resolved_level)
    root.propagate = False

    # Close and clear existing handlers so repeated calls never duplicate output.
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    root.addHandler(_DynamicStdoutHandler(level=resolved_level))
    target_file = _resolve_default_log_path() if log_file == "__DEFAULT__" else (Path(log_file) if log_file else None)
    if target_file is not None and str(target_file).strip():
        root.addHandler(_JsonlFileHandler(target_file, level=resolved_level))
    return root


def get_logger(layer: str) -> logging.Logger:
    """Return the standard logger for a layer (e.g. `scoring`, `cleaning`, `scraping`)."""
    name = (layer or "app").strip().lower()
    if name.startswith(f"{_ROOT_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")


def log_event(logger: logging.Logger, level: int, message: str, **data: Any) -> None:
    """Emit a standard log record with optional structured metadata for JSONL consumers."""
    logger.log(level, message, extra={"event_data": data} if data else None)
