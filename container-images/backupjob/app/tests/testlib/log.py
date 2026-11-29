"""
testlib.log
===========

Contains code to read the application's JSON log records in tests.
"""

import io
import json
from typing import Any


def log_records(stream: io.StringIO) -> list[dict[str, Any]]:
    """
    Returns the JSON records written to stream, one per line.
    """
    return [json.loads(line) for line in stream.getvalue().splitlines()]
