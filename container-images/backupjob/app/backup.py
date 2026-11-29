#!/usr/bin/env python3

import sys
from types import TracebackType

from backup.application import BackupApplication
from backup.log import logger


def log_unhandled_exception(
    exc_type: type[BaseException],
    exc: BaseException,
    tb: TracebackType | None,
) -> None:
    """
    Logs an exception that nothing handled as a JSON record, rather than as the
    interpreter's plain-text traceback.
    """
    logger(None).critical(
        "backup failed with an unhandled exception", exc_info=(exc_type, exc, tb)
    )


if __name__ == "__main__":
    sys.excepthook = log_unhandled_exception
    app = BackupApplication()
    sys.exit(app.main(sys.argv[1:]))
