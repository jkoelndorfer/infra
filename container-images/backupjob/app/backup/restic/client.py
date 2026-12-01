"""
backup.restic.client
====================

Contains the implementation for the restic client.
"""

from collections.abc import Sequence
import json
from pathlib import Path
from typing import Optional, Type, TypeVar

from ..cmd import CommandExecutorProtocol
from ..log import logger
from .error import ResticError, InvalidResticRepositoryPasswordError
from .model import (
    ResticResult,
    ResticBackupResult,
    ResticCheckResult,
    ResticForgetResult,
    ResticSnapshotsResult,
    ResticStatsResult,
    ResticReturnCode,
)


RR = TypeVar("RR", bound=ResticResult)


class ResticClient:
    """
    Client to the restic binary.

    This client provides only a subset of functionality needed to execute and verify backups.
    """

    def __init__(
        self,
        cmdexec: CommandExecutorProtocol,
        repository_path: str,
        password_file: Optional[Path],
        cache_dir: Optional[Path],
    ) -> None:
        self.cmdexec = cmdexec
        self.log = logger("restic.ResticClient")
        self.repository_path = repository_path
        self.password_file = password_file
        self.cache_dir = cache_dir

    def repository_is_initialized(self) -> bool:
        """
        Convenience function that determines if a repository has been initialized according to
        https://restic.readthedocs.io/en/stable/075_scripting.html#exit-codes.
        """
        result = self.run(
            "cat", "config", result_type=ResticResult, single_json_document=True
        )

        # See https://restic.readthedocs.io/en/stable/075_scripting.html#exit-codes.
        match result.returncode:
            case ResticReturnCode.RC_REPOSITORY_INITIALIZED:
                return True

            case ResticReturnCode.RC_REPOSITORY_NOT_INITIALIZED:
                return False

            case ResticReturnCode.RC_BAD_REPOSITORY_PASSWORD:
                raise InvalidResticRepositoryPasswordError(
                    "invalid repository password", result
                )

            case _:
                # Unhandled error.
                for m in result.messages:
                    self.log.error(f"restic error: {str(m)}")
                raise ResticError("unhandled error from restic", result)

    def backup(
        self, source: Path, skip_if_unchanged: bool, exclude_files: list[Path]
    ) -> ResticBackupResult:
        """
        Performs a restic backup for the given source directory.
        """
        optional_args: list[str] = list()
        if skip_if_unchanged:
            optional_args.append("--skip-if-unchanged")

        for p in exclude_files:
            optional_args.extend(["--exclude-file", str(p)])

        if source.is_dir():
            backup_src = "."
        else:
            backup_src = source.name

        # Here, we force use of relative paths. Using absolute paths means that if any
        # parent directory metadata changes, restic will produce a new snapshot [1],
        # which is almost certainly not what we want -- especially since this will
        # be running in a container via Kubernetes.
        #
        # [1]: https://restic.readthedocs.io/en/latest/040_backup.html#skip-creating-snapshots-if-unchanged
        return self.run(
            "backup",
            *optional_args,
            backup_src,
            result_type=ResticBackupResult,
            cwd=self.backup_root(source),
            single_json_document=False,
        )

    @classmethod
    def backup_root(cls, source: Path) -> Path:
        """
        Returns the directory that a backup of source runs in. Paths in its snapshot
        are relative to this directory.
        """
        if source.is_dir():
            return source
        return source.parent

    def diff(self, source_id: str, target_id: str, cwd: Path) -> ResticResult:
        """
        Lists the changes between two snapshots, running in cwd. Its messages are
        the changed paths, relative to the directory that the snapshots were taken
        in, followed by statistics [1].

        [1]: https://restic.readthedocs.io/en/stable/075_scripting.html#diff
        """
        return self.run(
            "diff",
            source_id,
            target_id,
            result_type=ResticResult,
            cwd=cwd,
            single_json_document=False,
        )

    def check(self, read_data: bool) -> ResticCheckResult:
        """
        Performs a repository check.
        """
        optional_args: list[str] = list()

        if read_data:
            optional_args.append("--read-data")

        return self.run(
            "check",
            *optional_args,
            result_type=ResticCheckResult,
            single_json_document=False,
        )

    def forget(
        self,
        keep_last: Optional[int] = None,
        keep_within_hourly: Optional[str] = None,
        keep_within_daily: Optional[str] = None,
        keep_within_weekly: Optional[str] = None,
        keep_within_monthly: Optional[str] = None,
        keep_within_yearly: Optional[str] = None,
        prune: bool = False,
        repack_small: bool = False,
    ) -> ResticForgetResult:
        """
        Prunes snapshots from the repository according to the provided parameters.

        The `keep_within` parameters expect duration indicating how snapshots will
        be maintained within the given window, e.g. "1y5m7d2h".

        See `restic forget --help` to for more information about the expected values
        for parameters to this function.
        """
        optional_args: list[str] = list()

        if keep_last is not None:
            optional_args.extend(["--keep-last", str(keep_last)])

        if keep_within_hourly is not None:
            optional_args.extend(["--keep-within-hourly", keep_within_hourly])

        if keep_within_daily is not None:
            optional_args.extend(["--keep-within-daily", keep_within_daily])

        if keep_within_weekly is not None:
            optional_args.extend(["--keep-within-weekly", keep_within_weekly])

        if keep_within_monthly is not None:
            optional_args.extend(["--keep-within-monthly", keep_within_monthly])

        if keep_within_yearly is not None:
            optional_args.extend(["--keep-within-yearly", keep_within_yearly])

        if prune:
            optional_args.append("--prune")

        if repack_small:
            optional_args.append("--repack-small")

        # --quiet is necessary here, otherwise restic will write non-JSON.
        return self.run(
            "forget",
            "--quiet",
            *optional_args,
            result_type=ResticForgetResult,
            single_json_document=True,
        )

    def full_cmd(self, *subcmd: str) -> list[str]:
        """
        Given a restic subcommand (e.g. `cat config` or `backup /path/to/source`), returns the
        full restic command to be invoked, including arguments that specify the repository path
        and path to the password file, among others.
        """
        cmd_common: list[str] = ["restic", "--repo", self.repository_path]

        if self.cache_dir is not None:
            cmd_common.extend(["--cache-dir", str(self.cache_dir)])

        if self.password_file is not None:
            cmd_common.extend(["--password-file", str(self.password_file)])

        cmd_common.append("--json")

        return [*cmd_common, *subcmd]

    def init(self) -> ResticResult:
        """
        Initializes the repository.
        """
        result = self.run("init", result_type=ResticResult, single_json_document=False)
        if result.returncode != ResticReturnCode.RC_OK:
            raise ResticError("failed initializing repository", result)
        return result

    def run(
        self,
        *cmd: str,
        result_type: Type[RR],
        single_json_document: bool,
        cwd: Optional[Path] = None,
    ) -> RR:
        """
        Runs restic with the given command, returning all the messages produced by restic.
        """
        if cwd is None:
            cwd = Path.cwd()
        assert isinstance(cwd, Path)

        full_cmd = self.full_cmd(*cmd)
        # Only stdout carries JSON. restic writes warnings and errors to stderr as
        # plain text, which cmdexec logs, so the streams are kept separate.
        proc = self.cmdexec(full_cmd, cwd=cwd, combine_stdout_stderr=False)
        decode_error: json.JSONDecodeError | None = None
        try:
            if single_json_document:
                json_obj = json.loads(proc.stdout)
                if isinstance(json_obj, list):
                    messages = json_obj
                else:
                    messages = [json_obj]
            else:
                messages = list(
                    map(lambda ln: json.loads(ln), proc.stdout.splitlines(b"\n"))
                )
        except json.JSONDecodeError as e:
            # A failed command may not produce JSON, and its return code already
            # reports the failure.
            decode_error = e
            messages = []

        result = result_type(
            repository=self.repository_path,
            cmd=list(cmd),
            full_cmd=full_cmd,
            returncode=proc.returncode,
            messages=messages,
        )

        if decode_error is not None and proc.returncode == ResticReturnCode.RC_OK:
            raise ResticError(
                f"restic succeeded, but its output is not JSON: {decode_error}",
                result,
            ) from decode_error

        return result

    def stats(self) -> ResticStatsResult:
        """
        Returns the statistics of the whole repository: the size of the data it
        stores, and how many snapshots it has.
        """
        return self.run(
            "stats",
            "--mode",
            "raw-data",
            result_type=ResticStatsResult,
            single_json_document=True,
        )

    def snapshots(
        self, latest: Optional[int] = None, snapshot_ids: Sequence[str] = ()
    ) -> ResticSnapshotsResult:
        """
        Lists the repository's snapshots, or only those with the given IDs.
        """
        optional_args: list[str] = list()
        if latest is not None:
            optional_args.extend(["--latest", str(latest)])

        return self.run(
            "snapshots",
            *optional_args,
            *snapshot_ids,
            result_type=ResticSnapshotsResult,
            single_json_document=True,
        )
