"""
Tests the ResticService class.
"""

import io
from os import geteuid
from pathlib import Path
from typing import Any

import pytest

from backup.cmd import cmdexec
from backup.report import BackupReport, BackupReportFieldAnnotation as A
from backup.restic import ResticClient, ResticService

from testlib import BackupSourceInfo, DataGenerator, log_records


@pytest.fixture
def nested_src(datagen: DataGenerator) -> Path:
    """
    Backup source directory where the "nested" directory has two children of its
    own, alongside a "plain" directory.
    """
    root = Path("nested-src")
    datagen.generate_random(root / "plain", 4, 64)
    datagen.generate_random(root / "nested" / "a", 2, 64)
    datagen.generate_random(root / "nested" / "b", 3, 64)
    return datagen.root / root


@pytest.fixture
def restic_service(restic_client: ResticClient) -> ResticService:
    """
    ResticService using a real ResticClient.

    Method calls made to the ResticService will invoke the restic binary
    and perform operations against a real repository.
    """
    return ResticService(restic_client)


class TestResticServiceIntegration:
    """
    Tests the ResticService class where the underlying client performs operations
    using the restic binary against an actual backup repository.
    """

    def test_backup_init_fail(
        self,
        backup_src_info: BackupSourceInfo,
        restic_dir: Path,
        restic_service: ResticService,
    ) -> None:
        """
        Tests backing up a directory when repository initialization fails.
        """
        if geteuid() == 0:
            # This test will not pass when run as root.
            #
            # It relies on using chmod to limit permissions on
            # the restic directory. The root user skips those
            # access checks.
            pytest.xfail("test does not pass when run as root")

        # Make the restic directory non-writable so repository initialization will fail.
        restic_dir.chmod(0o500)

        report = restic_service.backup(
            name="test_backup_init_fail",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )
        init_ok = report.find_one_field(lambda f: f.label == "Init OK")

        assert not report.successful
        assert report.result is not None
        assert report.result.returncode != 0
        assert init_ok is not None
        assert init_ok.data is False

        restic_dir.chmod(0o700)

    @pytest.mark.slow
    def test_backup_with_ignore(
        self,
        backup_src_info: BackupSourceInfo,
        restic_service: ResticService,
    ) -> None:
        """
        Tests running a backup with an ignore file.

        All files are ignored except for one -- the ignore file itself.
        """

        for d in backup_src_info.directories:
            with open(
                backup_src_info.path
                / d.path
                / restic_service.implicit_exclude_file_name,
                "w",
            ) as f:
                f.write("backupjob-datagen-*\n")

        report = restic_service.backup(
            name="test_backup_with_ignore",
            source=backup_src_info.path,
            for_each=True,
            skip_if_unchanged=True,
            exclude_files=[],
        )

        all_reports = list(report.all_reports())

        for r in all_reports[1:]:
            new_files = r.find_one_field(lambda f: f.label == "New Files")

            assert new_files is not None
            assert new_files.data == 1

    @pytest.mark.slow
    def test_backup_single_directory_uninitialized_repo(
        self, backup_src_info: BackupSourceInfo, restic_service: ResticService
    ) -> None:
        """
        Tests backing up a single directory, setting for_each = False, with a new, uninitialized repository.
        """
        report = restic_service.backup(
            name="test_backup_single_directory_uninitialized_repo",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )

        new_repo = report.find_one_field(lambda f: f.label == "New Repo")
        new_files = report.find_one_field(lambda f: f.label == "New Files")
        total_bytes_processed = report.find_one_field(
            lambda f: f.label == "Total Bytes Processed"
        )

        assert report.successful
        assert new_files is not None
        assert total_bytes_processed is not None
        assert new_repo is not None
        assert new_files.data == backup_src_info.total_count
        assert total_bytes_processed.data == backup_src_info.total_size
        assert new_repo.data is True

    @pytest.mark.slow
    def test_backup_each_directory_uninitialized_repo(
        self, backup_src_info: BackupSourceInfo, restic_service: ResticService
    ) -> None:
        """
        Tests backing up a directory, setting for_each = True, with a new, uninitialized repository.
        """
        report = restic_service.backup(
            name="test_backup_each_directory_uninitialized_repo",
            source=backup_src_info.path,
            for_each=True,
            skip_if_unchanged=False,
            exclude_files=[],
        )
        total_count = 0
        total_bytes_processed = 0

        all_reports = list(report.all_reports())

        assert len(all_reports) == backup_src_info.total_top_level_backup_targets + 1

        for r in all_reports:
            new_files = r.find_one_field(lambda f: f.label == "New Files")
            processed_data = r.find_one_field(
                lambda f: f.label == "Total Bytes Processed"
            )
            if new_files is not None:
                total_count += new_files.data
            if processed_data is not None:
                total_bytes_processed += processed_data.data

        assert total_count == backup_src_info.total_count
        assert total_bytes_processed == backup_src_info.total_size
        assert all(r.successful for r in all_reports)

    @pytest.mark.slow
    def test_double_backup_omittable_reports(
        self, backup_src_info: BackupSourceInfo, restic_service: ResticService
    ) -> None:
        """
        Tests that backing up directories with no changes to ensure that the
        directories without changes have reports where omittable is True.
        """
        restic_service.backup(
            name="test_double_backup_omittable_reports_first",
            source=backup_src_info.path,
            for_each=True,
            skip_if_unchanged=True,
            exclude_files=[],
        )
        report = restic_service.backup(
            name="test_double_backup_omittable_reports_second",
            source=backup_src_info.path,
            for_each=True,
            skip_if_unchanged=True,
            exclude_files=[],
        )

        all_reports = list(report.all_reports())
        omittable_reports = list(filter(lambda r: r.omittable, all_reports))
        num_reports = len(all_reports)

        # The top level "summary" report is always produced.
        #
        # Reports for each of the individual, backed-up directories
        # are excluded if no data has changed.
        expected_num_omitted_reports = num_reports - 1

        assert len(all_reports) == 4
        assert len(omittable_reports) == expected_num_omitted_reports

    @pytest.mark.slow
    def test_backup_backup_fail(
        self,
        backup_src_info: BackupSourceInfo,
        restic_service: ResticService,
    ) -> None:
        """
        Tests backing up a directory where initialization is successful, but the backup fails.
        """
        if geteuid() == 0:
            # This test will not pass when run as root.
            #
            # It relies on using chmod to limit permissions on
            # the restic directory. The root user skips those
            # access checks.
            pytest.xfail("test does not pass when run as root")

        backup_src_info.path.chmod(0o200)

        report = restic_service.backup(
            name="test_backup_backup_fail",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )

        error = report.find_one_field(lambda f: f.label == "Error")

        assert not report.successful
        if report.result is not None:
            assert report.result.returncode != 0
        assert error is not None

        backup_src_info.path.chmod(0o700)

    @pytest.mark.slow
    def test_check(
        self, backup_src_info: BackupSourceInfo, restic_service: ResticService
    ) -> None:
        """
        Performs a test backup, then performs a repository check.
        """
        restic_service.backup(
            name="test_check",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )
        check_report = restic_service.check()

        errors = check_report.find_one_field(lambda f: f.label == "Errors")
        repair_suggested = check_report.find_one_field(
            lambda f: f.label == "Repair Suggested"
        )
        prune_suggested = check_report.find_one_field(
            lambda f: f.label == "Prune Suggested"
        )

        assert check_report.successful
        assert errors is not None
        assert repair_suggested is not None
        assert prune_suggested is not None
        assert errors.data == 0
        assert repair_suggested.data is False
        assert prune_suggested.data is False

    @pytest.mark.slow
    def test_check_failure(
        self,
        backup_src_info: BackupSourceInfo,
        restic_service: ResticService,
        restic_repository_path: str,
    ) -> None:
        """
        Performs a test backup, then makes the repository unreadable, then performs a check.

        This tests the case where a restic check fails.
        """
        repo = Path(restic_repository_path)
        restic_service.backup(
            name="test_check_failure",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )

        repo.chmod(0o000)
        try:
            check_report = restic_service.check()

            assert not check_report.successful
            assert check_report.result is not None
            assert check_report.result.returncode != 0
        finally:
            repo.chmod(0o700)

    def test_compare_latest_snapshots_same_client(
        self, backup_src_info: BackupSourceInfo, restic_service: ResticService
    ) -> None:
        """
        Tests compare_latest_snapshots using the same restic client as both
        the local and remote client.
        """
        restic_service.backup(
            name="test_compare_latest_snapshots_same_client",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )
        compare_report = restic_service.compare_latest_snapshots(restic_service.client)
        local_snap_id = compare_report.find_one_field(
            lambda f: f.label == "Local Snapshot ID"
        )
        remote_snap_id = compare_report.find_one_field(
            lambda f: f.label == "Remote Snapshot ID"
        )

        assert compare_report.successful
        assert local_snap_id is not None
        assert remote_snap_id is not None
        assert local_snap_id.data == remote_snap_id.data

    @pytest.mark.slow
    def test_compare_latest_snapshots_different_repositories(
        self,
        backup_src_info: BackupSourceInfo,
        restic_remote_cache_dir: Path,
        restic_remote_repository_path: str,
        restic_password_file: Path,
        restic_service: ResticService,
    ) -> None:
        """
        Tests compare_latest_snapshots when the local and remote repositories are different.
        """
        remote_restic_client = ResticClient(
            cmdexec,
            restic_remote_repository_path,
            restic_password_file,
            restic_remote_cache_dir,
        )
        remote_restic_service = ResticService(remote_restic_client)

        restic_service.backup(
            name="test_compare_latest_snapshots_different_repositories_local",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )
        remote_restic_service.backup(
            name="test_compare_latest_snapshots_different_repositories_remote",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )

        report = restic_service.compare_latest_snapshots(remote_restic_client)
        local_snap_id = report.find_one_field(lambda f: f.label == "Local Snapshot ID")
        remote_snap_id = report.find_one_field(
            lambda f: f.label == "Remote Snapshot ID"
        )

        assert not report.successful
        assert local_snap_id is not None
        assert remote_snap_id is not None
        assert local_snap_id.data != remote_snap_id.data

    @pytest.mark.slow
    def test_prune_repack(
        self, backup_src_info: BackupSourceInfo, restic_service: ResticService
    ) -> None:
        """
        Tests the prune_repack method.
        """
        restic_service.backup(
            name="test_prune_repack backup 1",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )

        restic_service.backup(
            name="test_prune_repack backup 2",
            source=backup_src_info.path,
            for_each=False,
            skip_if_unchanged=False,
            exclude_files=[],
        )

        report = restic_service.prune_repack(
            name="Prune/Repack",
            keep_last=1,
            keep_within_hourly=None,
            keep_within_daily=None,
            keep_within_weekly=None,
            keep_within_monthly=None,
            keep_within_yearly=None,
        )

        snapshots_kept = report.find_one_field(lambda f: f.label == "Snapshots Kept")
        snapshots_removed = report.find_one_field(
            lambda f: f.label == "Snapshots Removed"
        )

        assert snapshots_kept is not None
        assert snapshots_kept.data == 1

        assert snapshots_removed is not None
        assert snapshots_removed.data == 1

        (repository,) = report.subreports
        size = repository.find_one_field(lambda f: f.label == "Size")
        snapshots = repository.find_one_field(lambda f: f.label == "Snapshots")
        assert repository.name == "Prune/Repack / Repository"
        assert repository.successful
        assert repository.omittable
        assert size is not None
        assert size.data > 0
        assert snapshots is not None
        assert snapshots.data == 1

    @pytest.mark.slow
    def test_prune_repack_stats_failure(
        self,
        changing_src: Path,
        restic_service: ResticService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """
        Tests that a failure to collect the repository's statistics is reported,
        without failing the prune.
        """
        backup_changing_src(restic_service, changing_src)

        def fail() -> None:
            raise RuntimeError("stats failed")

        monkeypatch.setattr(restic_service.client, "stats", fail)
        report = restic_service.prune_repack(
            name="Prune/Repack",
            keep_last=1,
            keep_within_hourly=None,
            keep_within_daily=None,
            keep_within_weekly=None,
            keep_within_monthly=None,
            keep_within_yearly=None,
        )

        (repository,) = report.subreports
        error = repository.find_one_field(lambda f: f.label == "Error")
        assert report.successful
        assert not repository.successful
        assert not repository.omittable
        assert error is not None
        assert error.data == "RuntimeError: stats failed"

    @pytest.mark.slow
    def test_backup_for_each_nested(
        self,
        nested_src: Path,
        restic_client: ResticClient,
        restic_service: ResticService,
    ) -> None:
        """
        Tests that a nested directory gets one snapshot for each of its children,
        and none of its own.
        """
        report = restic_service.backup(
            name="Nested",
            source=nested_src,
            for_each=True,
            skip_if_unchanged=True,
            exclude_files=[],
            nest=["nested"],
        )

        names = sorted(r.name for r in report.all_reports())
        snapshot_paths = sorted(
            str(p) for s in restic_client.snapshots().snapshots for p in s.paths
        )

        assert report.successful
        assert names == [
            "Nested",
            "Nested / nested",
            "Nested / nested / a",
            "Nested / nested / b",
            "Nested / plain",
        ]
        assert snapshot_paths == [
            str(nested_src / "nested" / "a"),
            str(nested_src / "nested" / "b"),
            str(nested_src / "plain"),
        ]

    @pytest.mark.slow
    def test_backup_for_each_nested_retention(
        self,
        nested_src: Path,
        restic_client: ResticClient,
        restic_service: ResticService,
    ) -> None:
        """
        Tests that the children of a nested directory are each retained as their
        own series of snapshots.
        """
        for i in range(2):
            restic_service.backup(
                name=f"Nested {i}",
                source=nested_src,
                for_each=True,
                skip_if_unchanged=False,
                exclude_files=[],
                nest=["nested"],
            )

        restic_service.prune_repack(
            name="Prune/Repack",
            keep_last=1,
            keep_within_hourly=None,
            keep_within_daily=None,
            keep_within_weekly=None,
            keep_within_monthly=None,
            keep_within_yearly=None,
        )

        snapshot_paths = sorted(
            str(p) for s in restic_client.snapshots().snapshots for p in s.paths
        )

        # One snapshot is kept for each of plain, nested/a, and nested/b.
        assert snapshot_paths == [
            str(nested_src / "nested" / "a"),
            str(nested_src / "nested" / "b"),
            str(nested_src / "plain"),
        ]

    @pytest.mark.slow
    def test_backup_for_each_nested_unchanged_omittable(
        self, nested_src: Path, restic_service: ResticService
    ) -> None:
        """
        Tests that a nested directory's report is omittable when none of its
        children changed.
        """
        for _ in range(2):
            report = restic_service.backup(
                name="Nested",
                source=nested_src,
                for_each=True,
                skip_if_unchanged=True,
                exclude_files=[],
                nest=["nested"],
            )

        not_omittable = [r.name for r in report.all_reports() if not r.omittable]

        assert report.successful
        assert not_omittable == ["Nested"]

    @pytest.mark.slow
    def test_backup_for_each_nested_missing(
        self, nested_src: Path, restic_service: ResticService
    ) -> None:
        """
        Tests that a nested directory that is not found fails the backup, while
        the other children are still backed up.
        """
        report = restic_service.backup(
            name="Nested",
            source=nested_src,
            for_each=True,
            skip_if_unchanged=True,
            exclude_files=[],
            nest=["nested", "absent"],
        )

        missing = report.find_one_field(
            lambda f: f.label == "Missing Nested Directories"
        )

        assert not report.successful
        assert missing is not None
        assert missing.data == "absent"
        assert all(r.successful for r in report.subreports)

    def test_backup_nest_requires_for_each(
        self, nested_src: Path, restic_service: ResticService
    ) -> None:
        """
        Tests that nest is rejected without for_each.
        """
        with pytest.raises(ValueError):
            restic_service.backup(
                name="Nested",
                source=nested_src,
                for_each=False,
                skip_if_unchanged=True,
                exclude_files=[],
                nest=["nested"],
            )


@pytest.fixture
def changing_src(tmpdir: Path) -> Path:
    """
    Backup source directory with a file to modify, a file to remove, and a
    directory to add a file to.
    """
    src = tmpdir / "changing-src"
    (src / "dir").mkdir(parents=True)
    (src / "modified").write_text("before")
    (src / "removed").write_text("removed")
    (src / "dir" / "kept").write_text("kept")
    return src


def change_records(log_stream: io.StringIO) -> list[dict[str, Any]]:
    """
    Returns the logged lines of restic diff that name a changed path.
    """
    return [
        r
        for r in log_records(log_stream)
        if r.get("output", {}).get("message_type") == "change"
    ]


def backup_changing_src(restic_service: ResticService, src: Path) -> BackupReport:
    """
    Backs up src, as a single source that is skipped if unchanged.
    """
    return restic_service.backup(
        name="Changing Backup",
        source=src,
        for_each=False,
        skip_if_unchanged=True,
        exclude_files=[],
    )


class TestResticServiceChanges:
    """
    Tests that the paths that each backup changed are logged.
    """

    @pytest.mark.slow
    def test_backup_logs_changes(
        self,
        changing_src: Path,
        restic_service: ResticService,
        log_stream: io.StringIO,
    ) -> None:
        """
        Tests that each path that a backup changed is logged, with the directory
        that its path is relative to.
        """
        backup_changing_src(restic_service, changing_src)
        (changing_src / "modified").write_text("after")
        (changing_src / "removed").unlink()
        (changing_src / "dir" / "added").write_text("added")

        report = backup_changing_src(restic_service, changing_src)

        changes = change_records(log_stream)
        assert report.successful
        assert {(c["output"]["modifier"], c["output"]["path"]) for c in changes} == {
            ("M", "/modified"),
            ("-", "/removed"),
            ("+", "/dir/added"),
        }
        assert {c["cwd"] for c in changes} == {str(changing_src)}

    @pytest.mark.slow
    def test_first_backup_logs_no_changes(
        self,
        changing_src: Path,
        restic_service: ResticService,
        log_stream: io.StringIO,
    ) -> None:
        """
        Tests that a source's first snapshot, which has no parent, lists no
        changes.
        """
        report = backup_changing_src(restic_service, changing_src)

        assert report.successful
        assert change_records(log_stream) == []

    @pytest.mark.slow
    def test_change_listing_failure(
        self,
        changing_src: Path,
        restic_service: ResticService,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """
        Tests that a failure to list a backup's changes is a warning, which does not
        fail the backup.
        """
        backup_changing_src(restic_service, changing_src)
        (changing_src / "modified").write_text("after")

        def fail(*_: object) -> None:
            raise RuntimeError("diff failed")

        monkeypatch.setattr(restic_service.client, "diff", fail)
        report = backup_changing_src(restic_service, changing_src)

        error = report.find_one_field(lambda f: f.label == "Change Listing Error")
        assert report.successful
        assert error is not None
        assert error.data == "RuntimeError: diff failed"
        assert error.annotation == A.WARNING
