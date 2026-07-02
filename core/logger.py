"""
Logger Factory

Returns a structured, per-agent logger. Each agent gets its own log file in
logs/ emitting one JSON object per line — satisfying Rule 8.1's requirement
to record timestamp, agent name, level, message, and structured context.
"""
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOGS_DIR = Path(__file__).parent.parent / "logs"


class _JsonFormatter(logging.Formatter):
    """Serialise every log record to a single JSON line."""

    def format(self, record: logging.LogRecord) -> str:
        doc: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "agent": record.name,
            "level": record.levelname,
            "msg": record.getMessage(),
        }
        if hasattr(record, "ctx"):
            doc["ctx"] = record.ctx  # type: ignore[attr-defined]
        if record.exc_info:
            doc["exc"] = self.formatException(record.exc_info)
        return json.dumps(doc, default=str)


def get_logger(agent_name: str, log_dir: Path | None = None) -> logging.Logger:
    """
    Return a structured logger for the named agent, creating it if needed.

    The logger writes DEBUG+ records to <log_dir>/<agent_name>.log as JSON
    and echoes WARNING+ records to stderr. Calling this function a second
    time with the same agent_name returns the existing logger without adding
    duplicate handlers.

    Parameters:
        agent_name: Short identifier, e.g. "discovery" or "keepa_client".
        log_dir: Override for the logs directory. Defaults to logs/.

    Returns:
        Configured logging.Logger.
    """
    resolved_dir = (log_dir or LOGS_DIR).resolve()
    resolved_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(agent_name)
    if logger.handlers:
        return logger

    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    fmt = _JsonFormatter()

    file_handler = logging.FileHandler(
        resolved_dir / f"{agent_name}.log", encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)
    stderr_handler.setFormatter(fmt)
    logger.addHandler(stderr_handler)

    return logger


def log_with_context(
    logger: logging.Logger, level: int, msg: str, **ctx: Any
) -> None:
    """
    Emit a structured log record with an attached context dict.

    Satisfies Rule 3.3's requirement to log API calls with timestamp,
    endpoint, status, and tokens consumed — callers pass those as kwargs.

    Parameters:
        logger: Logger returned by get_logger().
        level: logging constant (e.g. logging.INFO).
        msg: Human-readable message.
        **ctx: Arbitrary key-value pairs written to the record's "ctx" field.
    """
    if not logger.isEnabledFor(level):
        return
    record = logger.makeRecord(
        logger.name, level, "(n/a)", 0, msg, (), None
    )
    record.ctx = ctx  # type: ignore[attr-defined]
    logger.handle(record)
