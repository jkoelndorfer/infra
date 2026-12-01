"""
Tests command invocation helpers.
"""

import io
from pathlib import Path

import pytest

from backup.cmd import cmdexec, CommandExecutorProtocol

from testlib import log_records


class TestCmdExec:
    """
    Tests the command executor.
    """

    def test_invoke_successful_cmd(self) -> None:
        """
        Tests invocation of a successful command.
        """
        result = cmdexec(
            ["sh", "-c", "exit 0"], cwd=Path.cwd(), combine_stdout_stderr=True
        )

        assert result.returncode == 0

    def test_invoke_failed_cmd(self) -> None:
        """
        Tests invocation of a failed command.
        """
        result = cmdexec(
            ["sh", "-c", "exit 1"], cwd=Path.cwd(), combine_stdout_stderr=True
        )

        assert result.returncode == 1

    def test_stdout_stderr_combined(self) -> None:
        """
        Tests that the output from stdout and stderr are combined when
        combine_stdout_stderr is truthy.
        """

        result = cmdexec(
            ["sh", "-c", "printf 'stdout data\n'; printf 'stderr data\n' >&2"],
            cwd=Path.cwd(),
            combine_stdout_stderr=True,
        )

        assert result.stdout == b"stdout data\nstderr data\n"

    def test_stdout_stderr_separate(self) -> None:
        """
        Tests that the output from stdout and stderr are not separate when
        combine_stdout_stderr is falsy.
        """

        result = cmdexec(
            ["sh", "-c", "printf 'stdout data\n'; printf 'stderr data\n' >&2"],
            cwd=Path.cwd(),
            combine_stdout_stderr=False,
        )

        assert result.stdout == b"stdout data\n"
        assert result.stderr == b"stderr data\n"


class TestCmdExecLogging:
    """
    Tests the records that the command executor logs.
    """

    def test_logs_each_line(self, log_stream: io.StringIO) -> None:
        """
        Tests that each non-empty line of output is a record of its own, and that
        the command and its return code are logged.
        """
        cmd = ["sh", "-c", "printf 'one\\n\\n  \\ntwo\\n'; exit 3"]
        cmdexec(cmd, cwd=Path.cwd(), combine_stdout_stderr=True)

        records = log_records(log_stream)
        assert [r["msg"] for r in records[1:-1]] == ["one", "two"]
        assert all(r["stream"] == "stdout+stderr" for r in records[1:-1])
        assert all(r["command"] == cmd for r in records)
        assert all(r["cwd"] == str(Path.cwd()) for r in records[:-1])
        assert records[-1]["returncode"] == 3

    def test_logs_streams_separately(self, log_stream: io.StringIO) -> None:
        """
        Tests that stdout and stderr are labelled when they are kept apart.
        """
        cmdexec(
            ["sh", "-c", "printf 'out\\n'; printf 'err\\n' >&2"],
            cwd=Path.cwd(),
            combine_stdout_stderr=False,
        )

        lines = {r["msg"]: r["stream"] for r in log_records(log_stream)[1:-1]}
        assert lines == {"out": "stdout", "err": "stderr"}

    def test_logs_json_output_as_fields(self, log_stream: io.StringIO) -> None:
        """
        Tests that a line that is a JSON object is also logged as fields, and that
        other JSON values are logged only as text.
        """
        cmdexec(
            ["sh", "-c", 'printf \'{"message_type": "summary"}\\n[1]\\n\''],
            cwd=Path.cwd(),
            combine_stdout_stderr=True,
        )

        obj, arr = log_records(log_stream)[1:-1]
        assert obj["output"] == {"message_type": "summary"}
        assert arr["msg"] == "[1]"
        assert "output" not in arr
