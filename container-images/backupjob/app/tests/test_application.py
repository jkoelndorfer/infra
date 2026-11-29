"""
Tests the backup commandline application.
"""

from os import environ
from pathlib import Path
import random
import shutil
from string import ascii_letters, digits
from typing import Generator

import pytest

from backup.application import BackupApplication
from backup.metrics import MetricSample, VictoriaMetricsPusher
from backup.report import BackupReport, BackupReportFieldAnnotation as A

from testlib.backupsrc import BackupSourceInfo


@pytest.fixture
def backup_app_dir(tmpdir: Path) -> Path:
    """
    Path to a temporary directory for backup application test data.
    """
    d = tmpdir / "backup-app"
    d.mkdir(parents=True, exist_ok=True)

    return d


@pytest.fixture
def restic_backup_source(backup_app_dir: Path) -> Path:
    """
    Path to the source directory for restic backups.
    """
    d = backup_app_dir / "source"
    d.mkdir(parents=True, exist_ok=True)

    return d


@pytest.fixture
def restic_repository(backup_app_dir: Path) -> Path:
    """
    Path to the restic test repository.
    """
    d = backup_app_dir / "restic-repository"
    d.mkdir(parents=True, exist_ok=True)

    return d


@pytest.fixture
def restic_password() -> str:
    """
    Password for the restic repository.
    """
    chars = ascii_letters + digits
    return "".join(random.choice(chars) for _ in range(32))


@pytest.fixture
def restic_password_file(backup_app_dir: Path, restic_password: str) -> Path:
    """
    Path to the restic repository password file.
    """
    password_file = backup_app_dir / "password-file"

    with open(password_file, "w") as f:
        f.write(restic_password)

    return password_file


@pytest.fixture
def restic_cache_dir(backup_app_dir: Path) -> Path:
    """
    Path to the restic cache directory.
    """
    d = backup_app_dir / "restic-cache"
    d.mkdir(parents=True, exist_ok=True)

    return d


@pytest.fixture
def unset_google_chat_webhook_url() -> Generator[None]:
    """
    Fixture that ensures that GOOGLE_CHAT_WEBHOOK_URL is not set
    in the environment.
    """
    k = "GOOGLE_CHAT_WEBHOOK_URL"
    initial = environ.get(k, None)

    try:
        del environ[k]
    except KeyError:
        # The environment variable is already unset.
        pass

    yield

    if initial is not None:
        environ[k] = initial


@pytest.mark.live
class TestBackupApplicationIntegration:
    """
    Performs full, end-to-end tests of the backup application's functionality.
    """

    @pytest.mark.slow
    def test_full_backup_job(
        self,
        backup_src_info: BackupSourceInfo,
        restic_backup_source: Path,
        restic_cache_dir: Path,
        restic_password_file: Path,
        restic_repository: Path,
    ) -> None:
        """
        Tests an rclone sync, restic backup, and restic check.
        """

        url = environ.get("GOOGLE_CHAT_WEBHOOK_URL", None)
        if url is None or url == "":
            pytest.skip(
                "GOOGLE_CHAT_WEBHOOK_URL must be set to run test_full_backup_job"
            )

        rclone_sync_app = BackupApplication()
        restic_backup_app = BackupApplication()
        restic_prune_repack_app = BackupApplication()
        restic_check_app = BackupApplication()
        restic_compare_latest_snapshots_app = BackupApplication()

        rclone_sync_app.main(
            [
                "--name",
                "Data Sync",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "rclone",
                "sync",
                str(backup_src_info.path),
                str(restic_backup_source),
            ]
        )

        restic_backup_app.main(
            [
                "--name",
                "Data Backup",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                str(restic_repository),
                "--cache-dir",
                str(restic_cache_dir),
                "--password-file",
                str(restic_password_file),
                "backup",
                str(restic_backup_source),
            ]
        )

        restic_prune_repack_app.main(
            [
                "--name",
                "Prune/Repack",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                str(restic_repository),
                "--cache-dir",
                str(restic_cache_dir),
                "--password-file",
                str(restic_password_file),
                "prune-repack",
                "--keep-last",
                "5",
                "--keep-within-hourly",
                "48h",
                "--keep-within-daily",
                "30d",
                "--keep-within-weekly",
                "56d",
                "--keep-within-monthly",
                "24m",
                "--keep-within-yearly",
                "5y",
            ]
        )

        restic_check_app.main(
            [
                "--name",
                "Repository Check",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                str(restic_repository),
                "--cache-dir",
                str(restic_cache_dir),
                "--password-file",
                str(restic_password_file),
                "check",
            ]
        )

        restic_compare_latest_snapshots_app.main(
            [
                "--name",
                "Compare Snapshots",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                str(restic_repository),
                "--cache-dir",
                str(restic_cache_dir),
                "--password-file",
                str(restic_password_file),
                "compare-latest-snapshots",
                str(restic_repository),
            ]
        )

    @pytest.mark.usefixtures("unset_google_chat_webhook_url")
    def test_exception_without_google_chat_url(
        self,
        backup_src_info: BackupSourceInfo,
        restic_backup_source: Path,
    ) -> None:
        """
        Tests that the application raises an exception when there is no
        Google Chat webhook URL specified.
        """
        rclone_sync_app = BackupApplication()

        with pytest.raises(ValueError):
            rclone_sync_app.main(
                [
                    "--name",
                    "Data Sync",
                    "--reporter",
                    "googlechat",
                    "--metrics",
                    "disabled",
                    "rclone",
                    "sync",
                    str(backup_src_info.path),
                    str(restic_backup_source),
                ]
            )

    def test_failed_backup_job(
        self,
        restic_backup_source: Path,
        restic_cache_dir: Path,
        restic_password_file: Path,
        restic_repository: Path,
    ) -> None:
        """
        Tests a backup job that returns an code indicating failure.
        """
        # Delete the restic backup source, which should cause the backup to
        # fail because the directory does not exist.
        shutil.rmtree(restic_backup_source)

        restic_backup_app = BackupApplication()
        restic_backup_app.main(
            [
                "--name",
                "Failed Data Backup",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                str(restic_repository),
                "--cache-dir",
                str(restic_cache_dir),
                "--password-file",
                str(restic_password_file),
                "backup",
                str(restic_backup_source),
            ]
        )


@pytest.mark.slow
@pytest.mark.parametrize(
    "for_each",
    [pytest.param(False, id="single"), pytest.param(True, id="for-each")],
)
def test_restic_backup_for_each(
    backup_src_info: BackupSourceInfo,
    restic_cache_dir: Path,
    restic_password_file: Path,
    restic_repository: Path,
    for_each: bool,
) -> None:
    """
    Tests that a restic backup runs one backup per child of the source only
    when --for-each is passed.
    """
    app = BackupApplication()
    args = app.argparser().parse_args(
        [
            "--name",
            "Data Backup",
            "--reporter",
            "googlechat",
            "--metrics",
            "disabled",
            "restic",
            "--repository",
            str(restic_repository),
            "--cache-dir",
            str(restic_cache_dir),
            "--password-file",
            str(restic_password_file),
            "backup",
            *(["--for-each"] if for_each else []),
            str(backup_src_info.path),
        ]
    )

    report = app.restic_backup(args)
    subreports = list(report.all_reports())[1:]

    assert report.successful
    if for_each:
        assert len(subreports) == backup_src_info.total_top_level_backup_targets
    else:
        assert subreports == []


def test_restic_backup_nest_args() -> None:
    """
    Tests that --nest may be repeated.
    """
    args = (
        BackupApplication()
        .argparser()
        .parse_args(
            [
                "--name",
                "Data Backup",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                "repo",
                "--cache-dir",
                "cache",
                "--password-file",
                "password",
                "backup",
                "--for-each",
                "--nest",
                "game-saves",
                "--nest",
                "other",
                "src",
            ]
        )
    )

    assert args.nest == ["game-saves", "other"]


def test_restic_backup_nest_requires_for_each(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    Tests that --nest is rejected without --for-each, before any backup runs.
    """
    with pytest.raises(SystemExit) as e:
        BackupApplication().main(
            [
                "--name",
                "Data Backup",
                "--reporter",
                "googlechat",
                "--metrics",
                "disabled",
                "restic",
                "--repository",
                "repo",
                "--cache-dir",
                "cache",
                "--password-file",
                "password",
                "backup",
                "--nest",
                "game-saves",
                "src",
            ]
        )

    assert e.value.code == 2
    assert "--nest requires --for-each" in capsys.readouterr().err


class RecordingReporter:
    """
    Reporter that records the reports it is given instead of submitting them.
    """

    def __init__(self) -> None:
        self.reports: list[BackupReport] = []

    def report(self, backup_report: BackupReport) -> None:
        self.reports.append(backup_report)


class RecordingPusher:
    """
    Metrics pusher that records the samples it is given instead of pushing them,
    and raises the given exception, if any, after recording them.
    """

    def __init__(self, error: Exception | None = None) -> None:
        self.pushes: list[list[MetricSample]] = []
        self.error = error

    def push(self, samples: list[MetricSample]) -> None:
        self.pushes.append(samples)
        if self.error is not None:
            raise self.error

    def value(self, name: str) -> float:
        """
        Returns the value of the only sample with the given name.
        """
        (value,) = [s.value for p in self.pushes for s in p if s.name == name]
        return value


RESTIC_CHECK_ARGV = [
    "--name",
    "Restic Check",
    "--reporter",
    "googlechat",
    "--metrics",
    "victoriametrics",
    "restic",
    "--repository",
    "repo",
    "--cache-dir",
    "cache",
    "--password-file",
    "password",
    "check",
]


def recording_app(
    monkeypatch: pytest.MonkeyPatch, pusher: RecordingPusher
) -> tuple[BackupApplication, RecordingReporter]:
    """
    Returns an application that records its reports and metrics, and the reporter
    that records its reports.
    """
    app = BackupApplication()
    reporter = RecordingReporter()
    monkeypatch.setattr(app, "reporter", lambda _: reporter)
    monkeypatch.setattr(app, "metrics_pusher", lambda _: pusher)
    return app, reporter


def test_main_pushes_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Tests that an operation's metrics are pushed, labeled with the backup and the
    operation.
    """
    pusher = RecordingPusher()
    app, reporter = recording_app(monkeypatch, pusher)

    def restic_check(_: object) -> BackupReport:
        report: BackupReport = BackupReport("Repository Check")
        report.successful = True
        return report

    monkeypatch.setattr(app, "restic_check", restic_check)

    assert app.main(RESTIC_CHECK_ARGV) == BackupApplication.RC_OK

    assert len(pusher.pushes) == 1
    success = pusher.pushes[0][0]
    assert success.name == "backupjob_operation_success"
    assert success.labels == {"backup": "Restic Check", "operation": "restic_check"}
    assert success.value == 1
    assert len(reporter.reports) == 1


def test_main_reports_metrics_push_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Tests that a failure to push metrics is reported as an error, even for a report
    that would otherwise be omitted, without failing an operation that succeeded.
    """
    pusher = RecordingPusher(ConnectionError("connection refused"))
    app, reporter = recording_app(monkeypatch, pusher)

    def restic_check(_: object) -> BackupReport:
        report: BackupReport = BackupReport("Repository Check")
        report.successful = True
        report.omittable = True
        return report

    monkeypatch.setattr(app, "restic_check", restic_check)

    assert app.main(RESTIC_CHECK_ARGV) == BackupApplication.RC_OK

    (report,) = reporter.reports
    error = report.find_one_field(lambda f: f.label == "Metrics Error")
    assert error is not None
    assert error.data == "ConnectionError: connection refused"
    assert error.annotation == A.ERROR
    assert not report.omittable


def test_metrics_disabled() -> None:
    """
    Tests that no metrics are pushed when they are disabled.
    """
    app = BackupApplication()
    args = app.argparser().parse_args(
        [*RESTIC_CHECK_ARGV[:4], "--metrics", "disabled", *RESTIC_CHECK_ARGV[6:]]
    )

    assert app.metrics_pusher(args) is None


def test_metrics_victoriametrics(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Tests that the VictoriaMetrics pusher is configured from the environment.
    """
    monkeypatch.setenv("METRICS_PUSH_URL", "https://metrics.example/import\n")
    monkeypatch.setenv("METRICS_PUSH_USERNAME", "push")
    monkeypatch.setenv("METRICS_PUSH_PASSWORD", "secret")
    app = BackupApplication()
    args = app.argparser().parse_args(RESTIC_CHECK_ARGV)

    pusher = app.metrics_pusher(args)

    assert isinstance(pusher, VictoriaMetricsPusher)
    assert pusher.url == "https://metrics.example/import"
    assert pusher.username == "push"
    assert pusher.password == "secret"


@pytest.mark.parametrize(
    "missing", ["METRICS_PUSH_URL", "METRICS_PUSH_USERNAME", "METRICS_PUSH_PASSWORD"]
)
def test_metrics_victoriametrics_requires_environment(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """
    Tests that VictoriaMetrics metrics cannot be configured without each of
    their environment variables.
    """
    for name in ["METRICS_PUSH_URL", "METRICS_PUSH_USERNAME", "METRICS_PUSH_PASSWORD"]:
        monkeypatch.setenv(name, "value")
    monkeypatch.setenv(missing, "")
    app = BackupApplication()
    args = app.argparser().parse_args(RESTIC_CHECK_ARGV)

    with pytest.raises(ValueError, match=missing):
        app.metrics_pusher(args)


def test_main_reports_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Tests that an operation that raises an exception still has its failure
    reported and its metrics pushed, and that the exception is raised afterwards.
    """
    pusher = RecordingPusher()
    app, reporter = recording_app(monkeypatch, pusher)

    def fail(_: object) -> BackupReport:
        raise RuntimeError("restic output is not JSON")

    monkeypatch.setattr(app, "restic_check", fail)

    with pytest.raises(RuntimeError, match="not JSON"):
        app.main(RESTIC_CHECK_ARGV)

    assert len(reporter.reports) == 1
    report = reporter.reports[0]
    error = report.find_one_field(lambda f: f.label == "Error")
    assert report.name == "Restic Check"
    assert not report.successful
    assert error is not None
    assert error.data == "RuntimeError: restic output is not JSON"
    assert pusher.value("backupjob_operation_success") == 0
