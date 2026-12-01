"""
backup.restic.service
=====================

Contains the implementation for the restic service.
"""

from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from ..report import (
    BackupReport,
    BackupReportField as F,
    BackupReportFieldAnnotation as A,
)
from .client import ResticClient
from .error import ResticError
from .model import ResticCheckResult, ResticResult, ResticReturnCode


class ResticService:
    """
    Service providing high-level functionality over a restic repository.
    """

    def __init__(self, client: ResticClient) -> None:
        self.client = client
        self.implicit_exclude_file_name = "backupignore"

    def backup(
        self,
        name: str,
        source: Path,
        for_each: bool,
        skip_if_unchanged: bool,
        exclude_files: list[Path],
        nest: Collection[str] = (),
    ) -> BackupReport:
        """
        Performs a backup of the source directory, performing any required
        repository initialization first.

        If for_each is True, runs one backup for each directory and regular
        file that is a child of the source directory. A child directory whose
        name is in nest instead gets one backup for each of its own children,
        so each of those is retained as its own series of snapshots.
        """
        report = BackupReport(name=name)
        report.new_field("Repository", self.client.repository_path, lambda _: None)
        report.new_field("Directory", str(source), lambda _: None)
        new_backup_repo = report.new_field(
            "New Repo", False, lambda x: A.OK if not x else A.WARNING
        )
        init_ok = report.new_field("Init OK", False, lambda x: A.OK if x else A.ERROR)
        report.new_field("Start Time", datetime.now(), lambda _: None)
        end_time = report.new_field("End Time", datetime.now(), lambda _: None)

        if nest and not for_each:
            raise ValueError("nest requires for_each")

        exclude_files = exclude_files.copy()

        try:
            inited, result = self._init_repo(new_backup_repo, init_ok)
            if not inited:
                report.result = result
                return report

            if for_each:
                self._backup_for_each(
                    source, skip_if_unchanged, exclude_files.copy(), report, nest
                )
            else:
                self._backup_single(
                    source, skip_if_unchanged, exclude_files.copy(), report
                )

            return report
        finally:
            end_time.data = datetime.now()

    def check(self) -> BackupReport[ResticCheckResult]:
        """
        Performs a restic repository check.
        """
        report = BackupReport("Repository Check")
        report.new_field("Repository", self.client.repository_path, lambda _: None)
        report.new_field("Start Time", datetime.now(), lambda _: None)
        end_time = report.new_field("End Time", datetime.now(), lambda _: None)

        result = self.client.check(read_data=True)
        report.result = result

        if result.returncode != ResticReturnCode.RC_OK:
            report.new_field(
                "Error Code",
                result.returncode,
                lambda x: A.OK if x == ResticReturnCode.RC_OK else A.ERROR,
            )
            return report

        summary = result.summary
        assert summary is not None

        report.new_field(
            "Errors",
            summary.num_errors,
            lambda x: A.OK if x == 0 else A.ERROR,
        )
        report.new_field(
            "Repair Suggested",
            summary.suggest_repair_index,
            lambda x: A.OK if x is False else A.ERROR,
        )
        report.new_field(
            "Prune Suggested",
            summary.suggest_prune,
            lambda x: A.OK if x is False else A.ERROR,
        )

        if summary.num_errors == 0:
            report.successful = True

        end_time.data = datetime.now()

        return report

    def compare_latest_snapshots(self, remote_client: ResticClient) -> BackupReport:
        """
        Compares the most recent snapshot between the local repository
        (accessed this service object's ResticClient) and a remote
        repository (accessed via the remote_client).

        The report is successful if the local and remote repositories' latest
        snapshots are the same.
        """
        report = BackupReport("Snapshot Comparison")
        report.new_field(
            "Local Repository", self.client.repository_path, lambda _: None
        )
        report.new_field(
            "Remote Repository", remote_client.repository_path, lambda _: None
        )
        report.new_field("Start Time", datetime.now(), lambda _: None)
        end_time = report.new_field("End Time", datetime.now(), lambda _: None)
        local_snap_result = self.client.snapshots(latest=1)
        remote_snap_result = remote_client.snapshots(latest=1)
        no_snapshot = "(none)"

        report.result = (local_snap_result, remote_snap_result)

        local_snap_id = no_snapshot
        if len(local_snap_result.snapshots) > 0:
            local_snap_id = local_snap_result.snapshots[-1].id

        remote_snap_id = no_snapshot
        if len(remote_snap_result.snapshots) > 0:
            remote_snap_id = remote_snap_result.snapshots[-1].id

        report.new_field(
            "Local Snapshot ID",
            local_snap_id,
            lambda x: A.ERROR if local_snap_id == no_snapshot else None,
        )
        report.new_field(
            "Remote Snapshot ID",
            remote_snap_id,
            lambda x: A.ERROR if local_snap_id == no_snapshot else None,
        )

        if local_snap_id == remote_snap_id and local_snap_id != no_snapshot:
            report.successful = True

        end_time.data = datetime.now()

        return report

    def prune_repack(
        self,
        name: str,
        keep_last: Optional[int],
        keep_within_hourly: Optional[str],
        keep_within_daily: Optional[str],
        keep_within_weekly: Optional[str],
        keep_within_monthly: Optional[str],
        keep_within_yearly: Optional[str],
    ) -> BackupReport:
        """
        Prunes snapshots and repacks objects in the restic repository.

        The report has a subreport of the repository's statistics afterwards, as
        `_repository_stats` describes.
        """
        report = BackupReport(name)

        report.new_field("Repository", self.client.repository_path, lambda _: None)
        report.new_field("Start Time", datetime.now(), lambda _: None)

        result = self.client.forget(
            keep_last=keep_last,
            keep_within_hourly=keep_within_hourly,
            keep_within_daily=keep_within_daily,
            keep_within_weekly=keep_within_weekly,
            keep_within_monthly=keep_within_monthly,
            keep_within_yearly=keep_within_yearly,
            prune=True,
            repack_small=True,
        )
        report.result = result

        report.new_field("End Time", datetime.now(), lambda _: None)
        num_kept_snapshots = len(result.kept_snapshots)
        num_removed_snapshots = len(result.removed_snapshots)

        report.new_field("Snapshots Kept", num_kept_snapshots, lambda _: None)
        report.new_field(
            "Snapshots Removed",
            num_removed_snapshots,
            lambda x: A.WARNING if x > 10 else None,
        )

        if result.returncode == ResticReturnCode.RC_OK:
            report.successful = True

        self._repository_stats(report.new_subreport("Repository"))

        return report

    def _repository_stats(self, report: BackupReport) -> None:
        """
        Adds the repository's size and number of snapshots to report.

        The statistics are recorded for metrics, rather than to be read in every
        report, so the report is omittable when they were collected. It is not when
        collecting them failed, so that the failure is reported.
        """
        try:
            result = self.client.stats()
        except Exception as e:
            report.new_field(
                "Error", f"{type(e).__name__}: {e}", lambda _: A.MULTILINE_TEXT
            )
            return
        report.result = result

        if result.summary is None:
            report.new_field("Error Code", result.returncode, lambda _: A.ERROR)
            return

        report.new_field("Size", result.summary.total_size, lambda _: None)
        report.new_field(
            "Uncompressed Size", result.summary.total_uncompressed_size, lambda _: None
        )
        report.new_field("Snapshots", result.summary.snapshots_count, lambda _: None)
        report.successful = True
        report.omittable = True

    def _backup_for_each(
        self,
        source: Path,
        skip_if_unchanged: bool,
        exclude_files: list[Path],
        report: BackupReport,
        nest: Collection[str] = (),
    ) -> None:
        """
        Performs one restic backup for each directory inside source.

        A child directory whose name is in nest is backed up the same way, one
        level deeper: one restic backup for each of its own children.

        A subreport is produced for each backed-up directory if there were changes.
        """
        all_subreports: list[BackupReport] = list()
        missing_nest = set(nest)
        self._add_implicit_exclude_file(source, exclude_files)

        try:
            for p in source.iterdir():
                nested = p.name in nest and p.is_dir()
                if not (nested or p.is_file() or p.is_dir()):
                    continue
                if nested:
                    missing_nest.discard(p.name)
                subreport = BackupReport(f"{report.name} / {p.name}")
                all_subreports.append(subreport)
                subreport.new_field("Directory", str(p), lambda _: None)
                subreport.new_field("Start Time", datetime.now(), lambda _: None)
                backup_end = subreport.new_field(
                    "End Time", datetime.now(), lambda _: None
                )
                try:
                    if nested:
                        self._backup_for_each(
                            p, skip_if_unchanged, exclude_files.copy(), subreport
                        )
                        # The nested directory's own report only summarizes its
                        # children, so it is omitted when all of them are.
                        subreport.omittable = subreport.successful and all(
                            r.omittable for r in subreport.subreports
                        )
                    else:
                        self._backup_single(
                            p, skip_if_unchanged, exclude_files.copy(), subreport
                        )
                    report.add_subreport(subreport)
                finally:
                    backup_end.data = datetime.now()
        except Exception as e:
            report.new_field("Error", str(e), lambda _: None)

        if missing_nest:
            # A nested directory that is missing, or is not a directory, is
            # flagged so that it is not silently backed up some other way.
            report.new_field(
                "Missing Nested Directories",
                ", ".join(sorted(missing_nest)),
                lambda _: A.ERROR,
            )

        report.successful = (
            all(r.successful for r in all_subreports)
            and len(all_subreports) > 0
            and not missing_nest
        )

    def _backup_single(
        self,
        source: Path,
        skip_if_unchanged: bool,
        exclude_files: list[Path],
        report: BackupReport,
    ) -> None:
        """
        Performs a single directory backup.
        """
        self._add_implicit_exclude_file(source, exclude_files)

        try:
            result = self.client.backup(
                source, skip_if_unchanged, exclude_files=exclude_files
            )
        except Exception as e:  # pragma: nocover
            report.new_field("Error", str(e), lambda x: A.MULTILINE_TEXT)
            return

        report.result = result

        summary = result.summary

        if result.returncode != ResticReturnCode.RC_OK:
            report.new_field(
                "Error",
                "backup failed",
                lambda _: None,
            )
            return

        assert summary is not None
        snapshot_id = summary.snapshot_id

        report.new_field(
            "New Files",
            summary.files_new,
            lambda x: A.ERROR if x is None else None,
        )
        report.new_field(
            "Files Changed",
            summary.files_changed,
            lambda x: A.ERROR if x is None else None,
        )
        report.new_field(
            "Data Added",
            summary.data_added,
            lambda x: A.ERROR if x is None else None,
        )
        report.new_field(
            "Total Bytes Processed",
            summary.total_bytes_processed,
            lambda x: A.ERROR if x is None else None,
        )
        report.new_field(
            "Snapshot ID",
            snapshot_id,
            lambda x: A.ERROR if x is None else None,
        )

        if skip_if_unchanged and snapshot_id is None:
            report.omittable = True

        report.successful = True

        if snapshot_id is not None:
            self._log_changes(source, snapshot_id, report)

    def _log_changes(
        self, source: Path, snapshot_id: str, report: BackupReport
    ) -> None:
        """
        Lists the changes between the snapshot that a backup of source took and its
        parent, in the backup's directory. The command executor logs each changed
        path with that directory, so the logs record what each backup changed.

        The first snapshot of a source has no parent, and its changes are not
        listed: they are everything it holds. A failure to list the changes is
        reported as a warning, because the backup itself succeeded.
        """
        try:
            snapshots = self.client.snapshots(snapshot_ids=[snapshot_id])
            if snapshots.returncode != ResticReturnCode.RC_OK:
                raise ResticError("failed to look up the snapshot", snapshots)
            (snapshot,) = snapshots.snapshots
            if snapshot.parent is None:
                return

            diff = self.client.diff(
                snapshot.parent, snapshot_id, self.client.backup_root(source)
            )
            if diff.returncode != ResticReturnCode.RC_OK:
                raise ResticError("failed to list the snapshot's changes", diff)
        except Exception as e:
            report.new_field(
                "Change Listing Error",
                f"{type(e).__name__}: {e}",
                lambda _: A.WARNING,
            )

    def _add_implicit_exclude_file(
        self, source: Path, exclude_files: list[Path]
    ) -> None:
        """
        Adds the implicit backup exclude file to the list of exclude files.

        The implicit backup exclude file is at the root of the backup directory
        with the name "backupignore".
        """
        exclude_file_path = source / self.implicit_exclude_file_name

        try:
            if exclude_file_path.is_file():
                exclude_files.append(exclude_file_path)
        except Exception:
            # If we cannot determine whether the implicit exclude file is a file,
            # we probably can't read the backup source.
            #
            # We'll eat this error so that the backup tries to proceed.
            #
            # In the worst case, restic will fail and produce a result that can
            # be returned later.
            pass

    def _init_repo(
        self, new_backup_repo: F[bool], init_ok: F[bool]
    ) -> Tuple[bool, Optional[ResticResult]]:
        """
        Ensures the backup repository is initialized. Adds fields to the report
        to indicate the repository status.

        Returns True if initialization succeeds, False otherwise.
        """
        init_ok.data = False
        init_result: Optional[ResticResult] = None

        if not self.client.repository_is_initialized():
            new_backup_repo.data = True

            try:
                init_result = self.client.init()
            except ResticError as e:
                return False, e.result

            if init_result.returncode != ResticReturnCode.RC_OK:  # pragma: nocover
                # The client should always raise an exception if init fails.
                # Just in case, we double-check here.
                return False, init_result

        init_ok.data = True

        return True, init_result
