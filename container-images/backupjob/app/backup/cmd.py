"""
backup.cmd
==========

Contains code to invoke commands.
"""

from dataclasses import dataclass
import json
from pathlib import Path
from shlex import quote
import subprocess
import threading
from typing import IO, Any, Protocol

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

    Logs the command, each line of its output as it is written, and its return
    code, as `spawn` and `wait` describe.
    """
    return wait(spawn(cmd, cwd, combine_stdout_stderr))


@dataclass(frozen=True)
class RunningCommand:
    """
    A command that `spawn` started.
    """

    cmd: list[str]
    cwd: Path
    proc: subprocess.Popen[bytes]


def spawn(cmd: list[str], cwd: Path, combine_stdout_stderr: bool) -> RunningCommand:
    """
    Logs and starts a command, with its stdout and stderr piped to this process,
    and stderr sent to stdout if combine_stdout_stderr is true. Pass the result to
    `wait`, which reads the pipes.
    """
    if combine_stdout_stderr:
        stderr = subprocess.STDOUT
    else:
        stderr = subprocess.PIPE

    log.info(f"executing command {_quoted(cmd)}", extra={"command": cmd, "cwd": cwd})
    proc = subprocess.Popen(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=stderr)
    return RunningCommand(cmd, cwd, proc)


def wait(running: RunningCommand) -> subprocess.CompletedProcess[bytes]:
    """
    Waits for a command that `spawn` started, and returns its result.

    Logs each non-empty line of the command's output as a record of its own, as
    the command writes it, with the stream it came from and the directory the
    command runs in, which locates relative paths in the line. A line that is a
    JSON object, as restic and rclone print, is also logged as the record's
    `output` field, so that its fields are searchable. Logs the command's return
    code when it exits.
    """
    cmd, cwd, proc = running.cmd, running.cwd, running.proc
    assert proc.stdout is not None
    if proc.stderr is None:
        pipes = {"stdout+stderr": proc.stdout}
    else:
        pipes = {"stdout": proc.stdout, "stderr": proc.stderr}

    # Each pipe is read by a thread of its own, so that a command that fills one
    # pipe cannot block while this process waits on the other.
    output: dict[str, list[bytes]] = {stream: [] for stream in pipes}
    readers = [
        threading.Thread(
            target=_read_lines, args=(cmd, cwd, stream, pipe, output[stream])
        )
        for stream, pipe in pipes.items()
    ]
    for r in readers:
        r.start()
    for r in readers:
        r.join()
    returncode = proc.wait()

    log.info(
        f"command exited with return code {returncode}: {_quoted(cmd)}",
        extra={"command": cmd, "returncode": returncode},
    )
    stdout = b"".join(output.get("stdout", output.get("stdout+stderr", [])))
    stderr_output = output.get("stderr")
    return subprocess.CompletedProcess(
        cmd,
        returncode,
        stdout,
        None if stderr_output is None else b"".join(stderr_output),
    )


def _read_lines(
    cmd: list[str], cwd: Path, stream: str, pipe: IO[bytes], lines: list[bytes]
) -> None:
    """
    Reads pipe until it closes, collecting and logging each line.
    """
    with pipe:
        for raw in pipe:
            lines.append(raw)
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line.strip():
                continue
            extra: dict[str, Any] = {"command": cmd, "cwd": cwd, "stream": stream}
            try:
                parsed = json.loads(line)
            except ValueError:
                pass
            else:
                if isinstance(parsed, dict):
                    extra["output"] = parsed
            log.info(line, extra=extra)


def _quoted(cmd: list[str]) -> str:
    """
    Returns cmd as a shell would need it written.
    """
    return " ".join(quote(c) for c in cmd)


# Ensure cmdexec satisfies the CommandExecutorProtocol.
_: CommandExecutorProtocol = cmdexec
