"""
Tests the application's JSON logging.
"""

import io
import json
import logging
from pathlib import Path

from backup.log import JSONFormatter, configure, logger

from testlib import log_records


class TestJSONLogging:
    """
    Tests the JSON log format.
    """

    def test_record_fields(self, log_stream: io.StringIO) -> None:
        """
        Tests that a record holds its level, logger, message and context.
        """
        logger("test").info("hello %s", "world")

        [record] = log_records(log_stream)
        assert record["level"] == "info"
        assert record["logger"] == "johnk.infra.backupjob.test"
        assert record["msg"] == "hello world"
        assert record["backup"] == "Test Backup"
        assert "time" in record

    def test_extra_fields(self, log_stream: io.StringIO) -> None:
        """
        Tests that fields passed through extra are logged, and that values JSON
        cannot represent are logged as strings.
        """
        logger("test").info("msg", extra={"count": 3, "path": Path("/a/b")})

        [record] = log_records(log_stream)
        assert record["count"] == 3
        assert record["path"] == "/a/b"

    def test_extra_overrides_context(self, log_stream: io.StringIO) -> None:
        """
        Tests that a field passed through extra wins over a context field.
        """
        logger("test").info("msg", extra={"backup": "Other"})

        [record] = log_records(log_stream)
        assert record["backup"] == "Other"

    def test_exception(self, log_stream: io.StringIO) -> None:
        """
        Tests that an exception's traceback is logged in the same record.
        """
        try:
            raise ValueError("boom")
        except ValueError:
            logger("test").exception("failed")

        [record] = log_records(log_stream)
        assert record["level"] == "error"
        assert "ValueError: boom" in record["exception"]

    def test_single_line(self) -> None:
        """
        Tests that a message with newlines is still a single line of output.
        """
        r = logging.LogRecord("x", logging.INFO, "", 0, "a\nb", None, None)
        out = JSONFormatter().format(r)

        assert "\n" not in out
        assert json.loads(out)["msg"] == "a\nb"

    def test_reconfigure_replaces_handler(self, log_stream: io.StringIO) -> None:
        """
        Tests that configuring the logger again does not duplicate records.
        """
        stream = io.StringIO()
        configure(stream, logging.INFO, {})
        configure(stream, logging.INFO, {})
        logger("test").info("once")

        assert len(stream.getvalue().splitlines()) == 1
