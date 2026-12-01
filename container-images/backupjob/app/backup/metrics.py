"""
backup.metrics
==============

Contains code to derive metrics from an operation's backup report, and to push them.

The backup job runs too briefly to be scraped, so each operation pushes its
metrics once, when it finishes. Every metric is a gauge with a `backup` label,
the name passed with --name, and an `operation` label, the operation that ran,
such as `restic_backup`. Metrics about one report also have a `report` label,
the report's name.

Every operation pushes:

- `backupjob_operation_success`: 1 if the operation succeeded, otherwise 0.
- `backupjob_operation_duration_seconds`: how long the operation ran.
- `backupjob_operation_last_success_timestamp_seconds`: when the operation
  finished, pushed only if it succeeded. The age of its latest sample is the
  time since the last success.
- `backupjob_report_success`: for each report, including subreports, such as
  the one for each child of a --for-each backup, 1 if it succeeded, otherwise 0.

Reports also push the statistics of the command they are based on:

- restic backup: `backupjob_restic_backup_files`, by `state` (new, changed,
  unmodified), `backupjob_restic_backup_added_bytes`,
  `backupjob_restic_backup_processed_files`,
  `backupjob_restic_backup_processed_bytes`, and
  `backupjob_restic_backup_duration_seconds`.
- restic check: `backupjob_restic_check_errors`.
- restic forget: `backupjob_restic_forget_snapshots`, by `state` (kept, removed).
- restic stats: `backupjob_restic_repository_size_bytes`, after compression,
  `backupjob_restic_repository_uncompressed_size_bytes`, and
  `backupjob_restic_repository_snapshots`.
- rclone sync: `backupjob_rclone_sync_transferred_bytes`,
  `backupjob_rclone_sync_transferred_files`, `backupjob_rclone_sync_deleted_files`,
  and `backupjob_rclone_sync_errors`.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from requests import Session

from .rclone.model import RcloneSyncResult
from .report import BackupReport
from .restic.model import (
    ResticBackupResult,
    ResticCheckResult,
    ResticForgetResult,
    ResticStatsResult,
)

PREFIX = "backupjob"


@dataclass(frozen=True)
class MetricSample:
    """
    A single sample of a gauge.
    """

    name: str
    labels: dict[str, str]
    value: float


def operation_metrics(
    backup: str,
    operation: str,
    report: BackupReport,
    duration_seconds: float,
    finished: datetime,
) -> list[MetricSample]:
    """
    Returns the metrics of an operation that finished at the given time, which
    produced the given report.
    """
    labels = {"backup": backup, "operation": operation}

    def sample(name: str, value: float, **extra: str) -> MetricSample:
        return MetricSample(f"{PREFIX}_{name}", {**labels, **extra}, value)

    samples = [
        sample("operation_success", float(report.successful)),
        sample("operation_duration_seconds", duration_seconds),
    ]
    if report.successful:
        samples.append(
            sample("operation_last_success_timestamp_seconds", finished.timestamp())
        )

    for r in report.all_reports():
        samples.append(sample("report_success", float(r.successful), report=r.name))
        samples.extend(
            sample(name, value, report=r.name, **extra)
            for name, value, extra in _result_statistics(r.result)
        )

    return samples


def _result_statistics(result: object) -> list[tuple[str, float, dict[str, str]]]:
    """
    Returns the name, value, and extra labels of each statistic of the command
    result that a report is based on. Results without statistics, including those
    of failed commands, have none.
    """
    match result:
        case ResticBackupResult(summary=s) if s is not None:
            return [
                ("restic_backup_files", s.files_new, {"state": "new"}),
                ("restic_backup_files", s.files_changed, {"state": "changed"}),
                ("restic_backup_files", s.files_unmodified, {"state": "unmodified"}),
                ("restic_backup_added_bytes", s.data_added, {}),
                ("restic_backup_processed_files", s.total_files_processed, {}),
                ("restic_backup_processed_bytes", s.total_bytes_processed, {}),
                (
                    "restic_backup_duration_seconds",
                    (s.backup_end - s.backup_start).total_seconds(),
                    {},
                ),
            ]
        case ResticCheckResult(summary=s) if s is not None:
            return [("restic_check_errors", s.num_errors, {})]
        case ResticStatsResult(summary=s) if s is not None:
            return [
                ("restic_repository_size_bytes", s.total_size, {}),
                (
                    "restic_repository_uncompressed_size_bytes",
                    s.total_uncompressed_size,
                    {},
                ),
                ("restic_repository_snapshots", s.snapshots_count, {}),
            ]
        case ResticForgetResult():
            return [
                (
                    "restic_forget_snapshots",
                    len(result.kept_snapshots),
                    {"state": "kept"},
                ),
                (
                    "restic_forget_snapshots",
                    len(result.removed_snapshots),
                    {"state": "removed"},
                ),
            ]
        case RcloneSyncResult(stats=s):
            return [
                ("rclone_sync_transferred_bytes", s.bytes, {}),
                ("rclone_sync_transferred_files", s.transfers, {}),
                ("rclone_sync_deleted_files", s.deletes, {}),
                ("rclone_sync_errors", s.errors, {}),
            ]
        case _:
            return []


def render(samples: list[MetricSample]) -> str:
    """
    Renders samples in the Prometheus text exposition format [1], without
    timestamps, so that each is stored at the time it is received.

    [1]: https://prometheus.io/docs/instrumenting/exposition_formats/#text-based-format
    """
    lines = []
    for s in samples:
        labels = ",".join(f'{k}="{_escape(v)}"' for k, v in s.labels.items())
        lines.append(f"{s.name}{{{labels}}} {s.value!r}\n")
    return "".join(lines)


def _escape(value: str) -> str:
    """
    Escapes a label value for the Prometheus text exposition format.
    """
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsPusher(Protocol):
    """
    Protocol describing something that stores pushed metrics.
    """

    def push(self, samples: list[MetricSample]) -> None:
        """
        Pushes the samples, raising an exception if they were not accepted.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not provide an implementation"
        )  # pragma: nocover


class VictoriaMetricsPusher:
    """
    Pushes metrics to VictoriaMetrics' Prometheus text format import endpoint [1].

    [1]: https://docs.victoriametrics.com/victoriametrics/#how-to-import-data-in-prometheus-exposition-format
    """

    timeout_seconds = 30

    def __init__(
        self, url: str, username: str, password: str, session: Session
    ) -> None:
        self.url = url
        self.username = username
        self.password = password
        self.session = session

    def push(self, samples: list[MetricSample]) -> None:
        response = self.session.post(
            self.url,
            data=render(samples).encode(),
            auth=(self.username, self.password),
            headers={"Content-Type": "text/plain; version=0.0.4"},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()


# Ensure VictoriaMetricsPusher satisfies the MetricsPusher protocol.
_: type[MetricsPusher] = VictoriaMetricsPusher
