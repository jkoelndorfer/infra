#!/usr/bin/env python3
"""
logexec
=======

Runs a command and logs it as JSON: the command, each line of its output as it is
written, and its return code. Exits with the command's return code, so that it can
prefix each command of a script.

    logexec.py kubectl -n backup get pods

Like a shell, it exits with 127 if the command is not found, 126 if it cannot be
run, and 128 plus the signal's number if a signal ends the command. SIGTERM and
SIGINT are passed on to the command, so that stopping the container stops it too.
"""

from argparse import REMAINDER, ArgumentParser
import logging
from pathlib import Path
import signal
import sys
from types import FrameType

from backup import log
from backup.cmd import spawn, wait

_FORWARDED_SIGNALS = [signal.SIGTERM, signal.SIGINT]

_log = log.logger("logexec")


def main(argv: list[str]) -> int:
    """
    Runs the command in argv, and returns the exit code to exit with.
    """
    parser = ArgumentParser(
        description="Run a command and log it, and its output, as JSON."
    )
    parser.add_argument("command", nargs=REMAINDER, help="the command to run")
    args = parser.parse_args(argv)
    if not args.command:
        parser.error("a command is required")

    log.configure(sys.stderr, logging.INFO, {})
    try:
        running = spawn(args.command, Path.cwd(), combine_stdout_stderr=False)
    except FileNotFoundError:
        _log.error(
            f"command not found: {args.command[0]}", extra={"command": args.command}
        )
        return 127
    except PermissionError:
        _log.error(
            f"command cannot be run: {args.command[0]}", extra={"command": args.command}
        )
        return 126

    def forward(signum: int, frame: FrameType | None) -> None:
        running.proc.send_signal(signum)

    for s in _FORWARDED_SIGNALS:
        signal.signal(s, forward)

    returncode = wait(running).returncode
    if returncode < 0:
        return 128 - returncode
    return returncode


if __name__ == "__main__":
    sys.excepthook = log.log_unhandled_exception
    sys.exit(main(sys.argv[1:]))
