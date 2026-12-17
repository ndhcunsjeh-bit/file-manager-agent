from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path


class RedactingFilter(logging.Filter):
    _patterns = [
        re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"),
        re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "task_id"):
            record.task_id = "-"
        try:
            message = record.getMessage()
            for pattern in self._patterns:
                message = pattern.sub(r"\1[REDACTED]" if pattern.groups else "[REDACTED]", message)
            if record.args:
                record.msg = message
                record.args = ()
            else:
                record.msg = message
        except Exception:
            pass
        return True


def configure_logging(log_dir: Path, *, level: int = logging.INFO) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "app.log"
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        if getattr(handler, "_file_manager_handler", False):
            root.removeHandler(handler)
    handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler._file_manager_handler = True  # type: ignore[attr-defined]
    handler.addFilter(RedactingFilter())
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | task=%(task_id)s | %(message)s"
        )
    )
    root.addHandler(handler)
    logging.captureWarnings(True)
    return log_path


class TaskLogAdapter(logging.LoggerAdapter):
    def process(self, msg, kwargs):
        extra = dict(self.extra)
        extra.update(kwargs.get("extra", {}))
        extra.setdefault("task_id", "-")
        kwargs["extra"] = extra
        return msg, kwargs


def get_logger(name: str, task_id: str | None = None) -> logging.LoggerAdapter:
    return TaskLogAdapter(logging.getLogger(name), {"task_id": task_id or "-"})

