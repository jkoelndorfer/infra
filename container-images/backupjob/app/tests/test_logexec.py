"""
Tests the logexec command wrapper, by running it as the scripts that use it do.
"""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from typing import Any

LOGEXEC = Path(__file__).parent.parent / "logexec.py"


def logexec(*cmd: str) -> subprocess.Popen[bytes]:
    """
    Starts logexec with cmd, with its output piped to the test.
    """
    env = {**os.environ, "PYTHONPATH": str(LOGEXEC.parent)}
    return subprocess.Popen(
        [sys.executable, str(LOGEXEC), *cmd],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def records(output: bytes) -> list[dict[str, Any]]:
    """
    Returns the JSON records in output, one per line.
    """
    return [json.loads(line) for line in output.splitlines()]


class TestLogexec:
    """
    Tests the logexec command wrapper.
    """

    def test_logs_command_and_output(self) -> None:
        """
        Tests that logexec logs the command, each line of each stream, and the
        return code, and exits with the command's return code.
        """
        cmd = ["sh", "-c", "echo out; echo err >&2; exit 3"]
        proc = logexec(*cmd)
        stdout, stderr = proc.communicate(timeout=30)

        assert proc.returncode == 3
        assert stdout == b""
        start, *lines, end = records(stderr)
        assert start["command"] == cmd
        assert {(r["stream"], r["msg"]) for r in lines} == {
            ("stdout", "out"),
            ("stderr", "err"),
        }
        assert end["returncode"] == 3

    def test_command_not_found(self) -> None:
        """
        Tests that logexec exits with 127, as a shell does, for a command that does
        not exist.
        """
        proc = logexec("/nonexistent/command")
        _, stderr = proc.communicate(timeout=30)

        assert proc.returncode == 127
        start, error = records(stderr)
        assert start["command"] == ["/nonexistent/command"]
        assert error["level"] == "error"

    def test_requires_command(self) -> None:
        """
        Tests that logexec refuses to run without a command.
        """
        proc = logexec()
        proc.communicate(timeout=30)

        assert proc.returncode == 2

    def test_streams_and_forwards_signals(self) -> None:
        """
        Tests that output is logged while the command runs, and that SIGTERM is
        passed on to the command, whose death by it is reported as a shell does.
        """
        proc = logexec("sh", "-c", "echo ready; exec sleep 30")
        assert proc.stderr is not None

        records_seen = [json.loads(proc.stderr.readline()) for _ in range(2)]
        assert records_seen[1]["msg"] == "ready"

        proc.send_signal(signal.SIGTERM)
        _, rest = proc.communicate(timeout=10)

        assert proc.returncode == 128 + signal.SIGTERM
        [end] = records(rest)
        assert end["returncode"] == -signal.SIGTERM
