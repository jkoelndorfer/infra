"""
Tests metrics functionality.
"""

from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from requests import HTTPError, Session

from backup.metrics import (
    MetricSample,
    VictoriaMetricsPusher,
    operation_metrics,
    render,
)
from backup.rclone.model import RcloneSyncResult
from backup.report import BackupReport
from backup.restic.model import (
    ResticBackupResult,
    ResticCheckResult,
    ResticForgetResult,
    ResticReturnCode,
    ResticStatsResult,
)

FINISHED = datetime(2026, 11, 29, 3, 0, 0, tzinfo=UTC)
OPERATION = {"backup": "Backup Data", "operation": "restic_backup"}

SUMMARY = {
    "message_type": "summary",
    "snapshot_id": "abc123",
    "backup_start": "2026-11-29T02:58:00Z",
    "backup_end": "2026-11-29T02:59:30Z",
    "files_new": 1,
    "files_changed": 2,
    "files_unmodified": 3,
    "dirs_new": 0,
    "dirs_changed": 0,
    "dirs_unmodified": 0,
    "data_blobs": 0,
    "tree_blobs": 0,
    "data_added": 4096,
    "data_added_packed": 2048,
    "total_files_processed": 6,
    "total_bytes_processed": 8192,
}
"""
The summary of a restic backup that took 90 seconds.
"""


def restic_backup_result(
    returncode: int = ResticReturnCode.RC_OK,
) -> ResticBackupResult:
    """
    Returns the result of a restic backup with the SUMMARY, if it succeeded.
    """
    messages = [SUMMARY] if returncode == ResticReturnCode.RC_OK else []
    return ResticBackupResult(
        "repo", ["backup"], ["restic", "backup"], returncode, messages
    )


def samples_of(samples: list[MetricSample], name: str) -> list[MetricSample]:
    """
    Returns the samples with the given name.
    """
    return [s for s in samples if s.name == name]


def test_operation_metrics_success() -> None:
    """
    Tests the metrics of a successful operation.
    """
    report: BackupReport = BackupReport("Backup Data")
    report.successful = True

    samples = operation_metrics("Backup Data", "restic_backup", report, 12.5, FINISHED)

    assert samples == [
        MetricSample("backupjob_operation_success", OPERATION, 1),
        MetricSample("backupjob_operation_duration_seconds", OPERATION, 12.5),
        MetricSample(
            "backupjob_operation_last_success_timestamp_seconds",
            OPERATION,
            FINISHED.timestamp(),
        ),
        MetricSample(
            "backupjob_report_success", {**OPERATION, "report": "Backup Data"}, 1
        ),
    ]


def test_operation_metrics_failure() -> None:
    """
    Tests that a failed operation pushes no last success timestamp.
    """
    report: BackupReport = BackupReport("Backup Data")

    samples = operation_metrics("Backup Data", "restic_backup", report, 1, FINISHED)

    assert samples_of(samples, "backupjob_operation_success")[0].value == 0
    assert (
        samples_of(samples, "backupjob_operation_last_success_timestamp_seconds") == []
    )


def test_operation_metrics_subreports() -> None:
    """
    Tests that each subreport has its own success and statistics.
    """
    report: BackupReport = BackupReport("Backup Data")
    ok = report.new_subreport("ok")
    ok.successful = True
    ok.result = restic_backup_result()
    failed = report.new_subreport("failed")
    failed.result = restic_backup_result(1)

    samples = operation_metrics("Backup Data", "restic_backup", report, 1, FINISHED)

    assert [
        (s.labels["report"], s.value)
        for s in samples_of(samples, "backupjob_report_success")
    ] == [("Backup Data", 0), ("Backup Data / ok", 1), ("Backup Data / failed", 0)]
    # A failed backup has no summary, so it has no statistics.
    assert {
        s.labels["report"] for s in samples_of(samples, "backupjob_restic_backup_files")
    } == {"Backup Data / ok"}


def report_statistics(result: Any) -> dict[tuple[str, str | None], float]:
    """
    Returns the statistics of a report based on the given result, keyed by name
    and state label, without the prefix that all metrics share.
    """
    report: BackupReport = BackupReport("Report")
    report.result = result
    samples = operation_metrics("Backup", "operation", report, 1, FINISHED)
    return {
        (s.name.removeprefix("backupjob_"), s.labels.get("state")): s.value
        for s in samples
        if "report" in s.labels and s.name != "backupjob_report_success"
    }


def test_restic_backup_statistics() -> None:
    """
    Tests the statistics of a restic backup.
    """
    assert report_statistics(restic_backup_result()) == {
        ("restic_backup_files", "new"): 1,
        ("restic_backup_files", "changed"): 2,
        ("restic_backup_files", "unmodified"): 3,
        ("restic_backup_added_bytes", None): 4096,
        ("restic_backup_processed_files", None): 6,
        ("restic_backup_processed_bytes", None): 8192,
        ("restic_backup_duration_seconds", None): 90,
    }


def test_restic_check_statistics() -> None:
    """
    Tests the statistics of a restic check.
    """
    summary = {
        "message_type": "summary",
        "num_errors": 2,
        "broken_packs": None,
        "suggest_repair_index": False,
        "suggest_prune": False,
    }
    result = ResticCheckResult("repo", ["check"], ["restic", "check"], 0, [summary])

    assert report_statistics(result) == {("restic_check_errors", None): 2}


def test_restic_stats_statistics() -> None:
    """
    Tests the statistics of a restic stats of the whole repository.
    """
    stats = {
        "total_size": 1000,
        "total_uncompressed_size": 3000,
        "compression_ratio": 3,
        "total_blob_count": 10,
        "snapshots_count": 7,
    }
    result = ResticStatsResult("repo", ["stats"], ["restic", "stats"], 0, [stats])

    assert report_statistics(result) == {
        ("restic_repository_size_bytes", None): 1000,
        ("restic_repository_uncompressed_size_bytes", None): 3000,
        ("restic_repository_snapshots", None): 7,
    }


def test_restic_forget_statistics() -> None:
    """
    Tests the statistics of a restic forget.
    """
    snapshot = {
        "time": "2026-11-29T03:00:00Z",
        "tree": "tree",
        "paths": ["/data"],
        "hostname": "kserv",
        "username": "root",
        "program_version": "restic 0.18.0",
        "id": "abc123",
        "short_id": "abc",
        "summary": SUMMARY,
    }
    messages = [{"keep": [snapshot, snapshot], "remove": None}]
    result = ResticForgetResult("repo", ["forget"], ["restic", "forget"], 0, messages)

    assert report_statistics(result) == {
        ("restic_forget_snapshots", "kept"): 2,
        ("restic_forget_snapshots", "removed"): 0,
    }


def test_rclone_sync_statistics() -> None:
    """
    Tests the statistics of an rclone sync.
    """
    stats = {"bytes": 1024, "transfers": 3, "deletes": 1, "errors": 0}
    result = RcloneSyncResult(["sync"], ["rclone", "sync"], 0, [{"stats": stats}])

    assert report_statistics(result) == {
        ("rclone_sync_transferred_bytes", None): 1024,
        ("rclone_sync_transferred_files", None): 3,
        ("rclone_sync_deleted_files", None): 1,
        ("rclone_sync_errors", None): 0,
    }


def test_render() -> None:
    """
    Tests that samples are rendered in the Prometheus text exposition format, with
    label values escaped.
    """
    samples = [
        MetricSample("a_metric", {"x": "1"}, 1),
        MetricSample("b_metric", {"x": 'quote" slash\\ line\nend', "y": "2"}, 0.5),
    ]

    assert render(samples) == (
        'a_metric{x="1"} 1\nb_metric{x="quote\\" slash\\\\ line\\nend",y="2"} 0.5\n'
    )


@pytest.fixture
def session_mock() -> MagicMock:
    """
    A requests.Session mock.
    """
    return cast(MagicMock, create_autospec(Session))


def test_victoriametrics_push(session_mock: MagicMock) -> None:
    """
    Tests that samples are posted to VictoriaMetrics with basic authentication.
    """
    pusher = VictoriaMetricsPusher("https://metrics/import", "push", "pw", session_mock)
    samples = [MetricSample("a_metric", {"x": "1"}, 1)]

    pusher.push(samples)

    session_mock.post.assert_called_once()
    args, kwargs = session_mock.post.call_args
    assert args == ("https://metrics/import",)
    assert kwargs["data"] == render(samples).encode()
    assert kwargs["auth"] == ("push", "pw")
    assert kwargs["timeout"] > 0


def test_victoriametrics_push_rejected(session_mock: MagicMock) -> None:
    """
    Tests that a push that VictoriaMetrics rejects raises an error.
    """
    session_mock.post.return_value.raise_for_status.side_effect = HTTPError("401")
    pusher = VictoriaMetricsPusher("https://metrics/import", "push", "pw", session_mock)

    with pytest.raises(HTTPError, match="401"):
        pusher.push([MetricSample("a_metric", {}, 1)])
