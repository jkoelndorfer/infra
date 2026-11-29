"""
backup.log
==========

Contains logging helper code.

The application logs one JSON object per line, so that the log collector can turn
each record's fields into searchable fields. Each object holds the record's time,
level, logger and message, any fields passed through `extra`, and the formatted
exception, if there is one.
"""

from datetime import UTC, datetime
import json
import logging
from types import TracebackType
from typing import Any, TextIO

LOG_PREFIX = "johnk.infra.backupjob"

# The attributes that every LogRecord has. Anything else on a record was passed
# through `extra`.
_RECORD_ATTRIBUTES = frozenset(
    vars(logging.LogRecord("", logging.NOTSET, "", 0, "", None, None))
) | {"message", "asctime"}


def logger(name: str | None) -> logging.Logger:
    """
    Returns a logger in this application's logging namespace.

    If name is None, returns the root logger for this application.
    """
    if name is None:
        log_name = LOG_PREFIX
    else:
        log_name = f"{LOG_PREFIX}.{name}"
    return logging.getLogger(log_name)


class JSONFormatter(logging.Formatter):
    """
    Formats each log record as a single-line JSON object.
    """

    def format(self, record: logging.LogRecord) -> str:
        doc: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for k, v in vars(record).items():
            if k not in _RECORD_ATTRIBUTES:
                doc[k] = v
        if record.exc_info is not None:
            doc["exception"] = self.formatException(record.exc_info)
        if record.stack_info is not None:
            doc["stack"] = self.formatStack(record.stack_info)
        # Values that JSON cannot represent, such as paths, are logged as strings
        # rather than failing the record.
        return json.dumps(doc, default=str)


class ContextFilter(logging.Filter):
    """
    Adds the same fields to every record that passes through it, such as the name
    of the backup being performed.
    """

    def __init__(self, fields: dict[str, Any]) -> None:
        super().__init__()
        self.fields = fields

    def filter(self, record: logging.LogRecord) -> bool:
        for k, v in self.fields.items():
            if not hasattr(record, k):
                setattr(record, k, v)
        return True


def configure(stream: TextIO, level: int, context: dict[str, Any]) -> None:
    """
    Configures the application's logger to write JSON records to stream, with the
    given context fields on every record.

    Configuring again replaces the previous configuration.
    """
    handler = logging.StreamHandler(stream=stream)
    handler.setFormatter(JSONFormatter())
    handler.addFilter(ContextFilter(context))
    log = logger(None)
    for h in list(log.handlers):
        log.removeHandler(h)
    log.addHandler(handler)
    log.setLevel(level)


def log_unhandled_exception(
    exc_type: type[BaseException],
    exc: BaseException,
    tb: TracebackType | None,
) -> None:
    """
    Logs an exception that nothing handled as a JSON record, rather than as the
    interpreter's plain-text traceback. Install it as `sys.excepthook`.
    """
    logger(None).critical(
        "failed with an unhandled exception", exc_info=(exc_type, exc, tb)
    )
