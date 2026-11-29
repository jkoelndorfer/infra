"""
backup.cmd
==========

Contains code to invoke commands.
"""

import json
from pathlib import Path
from shlex import quote
import subprocess
from typing import Any, Protocol

from .log import logger

log = logger("cmd")


class CommandExecutorProtocol(Protocol):
    """
    Protocol describing a command executor.
    """

    def __call__(
        self, cmd: list[str], cwd: Path, combine_stdout_stderr: bool
    ) -> subprocess.CompletedProcess[bytes]:
        """
        Invokes the given command and returns the resulting CompletedProcess.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not provide an implementation"
        )  # pragma: nocover


def cmdexec(
    cmd: list[str], cwd: Path, combine_stdout_stderr: bool
) -> subprocess.CompletedProcess[bytes]:
    """
    Command runner that maintains separate stdout and stderr streams.

    Logs the command, each line of its output as a record of its own, and its
    return code. A line that is a JSON object, as restic and rclone print, is also
    logged as the record's `output` field, so that its fields are searchable.
    """
    if combine_stdout_stderr:
        stderr = subprocess.STDOUT
    else:
        stderr = subprocess.PIPE

    command = " ".join(quote(c) for c in cmd)
    log.info(f"executing command {command}", extra={"command": cmd, "cwd": cwd})
    proc = subprocess.run(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=stderr)
    if combine_stdout_stderr:
        _log_output(cmd, "stdout+stderr", proc.stdout)
    else:
        _log_output(cmd, "stdout", proc.stdout)
        _log_output(cmd, "stderr", proc.stderr)
    log.info(
        f"command exited with return code {proc.returncode}: {command}",
        extra={"command": cmd, "returncode": proc.returncode},
    )
    return proc


def _log_output(cmd: list[str], stream: str, output: bytes) -> None:
    """
    Logs each non-empty line of a command's output.
    """
    for line in output.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        extra: dict[str, Any] = {"command": cmd, "stream": stream}
        try:
            parsed = json.loads(line)
        except ValueError:
            pass
        else:
            if isinstance(parsed, dict):
                extra["output"] = parsed
        log.info(line, extra=extra)


# Ensure cmdexec satisfies the CommandExecutorProtocol.
_: CommandExecutorProtocol = cmdexec
