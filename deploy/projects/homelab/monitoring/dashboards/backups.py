"""
projects.homelab.monitoring.dashboards.backups
==============================================

This module defines a Grafana dashboard of the backup job that homelab.backup
provisions: whether each backup succeeded, and when it last did, how long backups
take, how much the repository stores, and which files each backup changed.

The metrics are those that the backup job pushes when each of its operations
finishes, which `backup.metrics` in the backupjob image describes. Each backup is
named by its backup label, the name that the workflow gives it, and every sample has
an environment label, the environment that pushed it.

The changed files come from the backup job's logs, which Fluent Bit collects. After
each backup, the job logs restic's diff of its snapshot against the snapshot before,
one line of JSON per changed path, whose fields Fluent Bit stores under `app`. Each
path is relative to the directory that the backup ran in, which the line's cwd field
holds.
"""

from typing import Any

from infralib import DeploymentContext, Environment

from ..fluent_bit import APP_FIELD, NAMESPACE_FIELD
from .common import (
    DATASOURCE,
    Dashboard,
    color_text,
    column,
    legend_var,
    logs,
    logs_table,
    row,
    stat,
    table,
    target,
    timeseries,
    value_mappings,
)

UID = "homelab-backups"

_ENVIRONMENT_VARIABLE = "environment"
_PATH_VARIABLE = "path"

_SELECTOR = f'{_ENVIRONMENT_VARIABLE}="${_ENVIRONMENT_VARIABLE}"'

# The backup namespaces are named <environment>-backup. This is spelled out because
# homelab.backup depends on this project.
_STREAM = f'_stream:{{{NAMESPACE_FIELD}="${_ENVIRONMENT_VARIABLE}-backup"}}'

_RUN_INTERVAL = "25h"
"""
How far back a graph looks for each point's latest sample. Backups run once a day
and push once per run, so this carries each run's values until the next run.
"""

_LATEST_INTERVAL = "30d"
"""
How far back the status panels look for each backup's latest run, so that a backup
that stopped running still shows its last result.
"""

# The fields of the backup job's log lines, and of restic's diff output [1].
#
# [1]: https://restic.readthedocs.io/en/stable/075_scripting.html#diff
_BACKUP = f"{APP_FIELD}.backup"
_LEVEL = f"{APP_FIELD}.level"
_CWD = f"{APP_FIELD}.cwd"
_MESSAGE_TYPE = f"{APP_FIELD}.output.message_type"
_CHANGED_PATH = f"{APP_FIELD}.output.path"
_MODIFIER = f"{APP_FIELD}.output.modifier"

# restic diff's modifiers that change a file's contents or existence. Changes to
# metadata alone (U) are left out.
_ADDED = "+"
_REMOVED = "-"
_MODIFIED = "M"
_TYPE_CHANGED = "T"

_SUCCESS = {1: ("Succeeded", "green"), 0: ("Failed", "red")}

_HOUR = 60 * 60


def backups_dashboard(dctx: DeploymentContext) -> Dashboard:
    """
    Returns the backups dashboard.
    """
    modifiers = ", ".join(
        f'"{m}"' for m in [_ADDED, _REMOVED, _MODIFIED, _TYPE_CHANGED]
    )
    changes = (
        f"{_STREAM} {_MESSAGE_TYPE}:=change {_MODIFIER}:in({modifiers}) "
        f'({_CWD}:~"${_PATH_VARIABLE}" or {_CHANGED_PATH}:~"${_PATH_VARIABLE}")'
    )

    panels = [
        row("Status", y=0),
        _last_results(y=1),
        _since_last_success(y=6),
        _failed_reports({"h": 7, "w": 12, "x": 0, "y": 10}),
        _results_over_time({"h": 7, "w": 12, "x": 12, "y": 10}),
        row("Runs", y=17),
        _by_backup(
            "Duration",
            "How long each backup's latest run took.",
            "backupjob_operation_duration_seconds",
            "s",
            {"h": 8, "w": 12, "x": 0, "y": 18},
            stacked=False,
        ),
        _by_backup(
            "Data added",
            "The data that each backup's latest run added to the repository, "
            "before compression.",
            "backupjob_restic_backup_added_bytes",
            "bytes",
            {"h": 8, "w": 12, "x": 12, "y": 18},
            stacked=True,
        ),
        row("Storage", y=26),
        stat(
            "Repository size",
            "The data that the local restic repository stores, after compression. "
            "The S3 repository is a copy of it.",
            _latest("max", "backupjob_restic_repository_size_bytes"),
            "bytes",
            x=0,
            y=27,
        ),
        stat(
            "Uncompressed size",
            "The data that the local restic repository stores, before compression.",
            _latest("max", "backupjob_restic_repository_uncompressed_size_bytes"),
            "bytes",
            x=6,
            y=27,
        ),
        stat(
            "Snapshots",
            "The snapshots in the local restic repository, after the latest prune.",
            _latest("max", "backupjob_restic_repository_snapshots"),
            "short",
            x=12,
            y=27,
            decimals=0,
        ),
        stat(
            "Uploaded to S3",
            "The data that the latest sync of the repository to S3 uploaded.",
            _latest("sum", "backupjob_rclone_sync_transferred_bytes"),
            "bytes",
            x=18,
            y=27,
        ),
        _stepped(
            timeseries(
                "Repository size",
                "The data that the local restic repository stores, before and after "
                "compression.",
                [
                    target(
                        _latest("max", "backupjob_restic_repository_size_bytes"),
                        legend="Compressed",
                    ),
                    target(
                        _latest(
                            "max",
                            "backupjob_restic_repository_uncompressed_size_bytes",
                        ),
                        legend="Uncompressed",
                        ref_id="B",
                    ),
                ],
                {"h": 8, "w": 12, "x": 0, "y": 31},
                "bytes",
                stacked=False,
                fill_opacity=0,
            )
        ),
        _stepped(
            timeseries(
                "Snapshots",
                "The snapshots in the local restic repository after each prune, and "
                "how many the prune removed.",
                [
                    target(
                        _latest("max", "backupjob_restic_repository_snapshots"),
                        legend="Snapshots",
                    ),
                    target(
                        _latest(
                            "sum",
                            'backupjob_restic_forget_snapshots{state="removed"}',
                        ),
                        legend="Removed by prune",
                        ref_id="B",
                    ),
                ],
                {"h": 8, "w": 12, "x": 12, "y": 31},
                "short",
                stacked=False,
                fill_opacity=0,
            )
        ),
        row("Changed files", y=39),
        _changes_by_source(changes, {"h": 12, "w": 9, "x": 0, "y": 40}),
        logs(
            "Changed files",
            "The files that each backup added (+), removed (-), modified (M), or "
            "changed the type of (T), newest first, under the backup's directory. A "
            "source's first snapshot lists none. The Path variable narrows these to "
            "the paths that match.",
            f'{changes} | format "<{_BACKUP}>: <{_MODIFIER}> <{_CWD}><{_CHANGED_PATH}>" '
            "as _msg",
            {"h": 12, "w": 15, "x": 9, "y": 40},
        ),
        row("Errors", y=52),
        logs(
            "Errors",
            "The backup job's errors, such as a command that failed or metrics that "
            "could not be pushed.",
            f"{_STREAM} {_LEVEL}:in(error, critical)",
            {"h": 10, "w": 24, "x": 0, "y": 53},
        ),
    ]
    for i, panel in enumerate(panels, start=1):
        panel["id"] = i

    return {
        "uid": UID,
        "title": "Backups",
        "description": (
            "Whether each backup succeeded, how much the backup repository stores, "
            "and which files each backup changed."
        ),
        "tags": ["backup"],
        "editable": True,
        "graphTooltip": 1,
        "schemaVersion": 39,
        "time": {"from": "now-7d", "to": "now"},
        "refresh": "5m",
        "timezone": "browser",
        "templating": {"list": [_environment_variable(), _path_variable()]},
        "annotations": {"list": []},
        "links": [],
        "panels": panels,
    }


def _environment_variable() -> dict[str, Any]:
    """
    Returns the variable that selects the environment whose backups to show. Every
    environment pushes its metrics to prod's VictoriaMetrics.
    """
    environments = [str(e) for e in [Environment.PROD, Environment.DEV]]
    return {
        "name": _ENVIRONMENT_VARIABLE,
        "label": "Environment",
        "type": "custom",
        "query": ",".join(environments),
        "multi": False,
        "includeAll": False,
        "current": {
            "selected": True,
            "text": environments[0],
            "value": environments[0],
        },
        "options": [
            {"selected": i == 0, "text": e, "value": e}
            for i, e in enumerate(environments)
        ],
    }


def _path_variable() -> dict[str, Any]:
    return {
        "name": _PATH_VARIABLE,
        "label": "Path",
        "description": (
            "A regular expression of the paths whose changes to show, matched against "
            "the backup's directory or the path under it. Empty shows every change."
        ),
        "type": "textbox",
        "query": "",
        "current": {"text": "", "value": ""},
    }


def _latest(aggregation: str, metric: str) -> str:
    """
    Returns a query of the latest value of metric at each point, aggregated across
    its series. metric may include a label selector, which is merged with the
    environment's.
    """
    if metric.endswith("}"):
        selector = f"{metric[:-1]},{_SELECTOR}}}"
    else:
        selector = f"{metric}{{{_SELECTOR}}}"
    return f"{aggregation}(last_over_time({selector}[{_RUN_INTERVAL}]))"


def _success_mappings() -> list[dict[str, Any]]:
    return list(value_mappings(_SUCCESS)["value"])


def _last_results(y: int) -> dict[str, Any]:
    """
    Returns a tile per backup that shows whether its latest run succeeded.
    """
    panel = stat(
        "Last result",
        "Whether each backup's latest run succeeded. A backup that has not run "
        "lately keeps its last result; Since last success shows how long ago that "
        "was.",
        "max by (backup) (last_over_time("
        f"backupjob_operation_success{{{_SELECTOR}}}[{_LATEST_INTERVAL}]))",
        "none",
        x=0,
        y=y,
        thresholds=[
            {"color": "red", "value": None},
            {"color": "green", "value": 1},
        ],
        legend=legend_var("backup"),
    )
    panel["gridPos"] = {"h": 5, "w": 24, "x": 0, "y": y}
    panel["fieldConfig"]["defaults"]["mappings"] = _success_mappings()
    panel["options"] |= {
        "colorMode": "background",
        "graphMode": "none",
        "textMode": "value_and_name",
    }
    return panel


def _since_last_success(y: int) -> dict[str, Any]:
    """
    Returns a tile per backup that shows how long ago it last succeeded. Backups run
    daily, so more than a day means that a run failed or did not happen.
    """
    panel = stat(
        "Since last success",
        "How long ago each backup last succeeded. Backups run daily, so this turns "
        "amber after 26 hours and red after 50, when a run failed or did not "
        "happen. A backup that has not succeeded in 30 days is not shown.",
        "time() - max by (backup) (last_over_time("
        f"backupjob_operation_last_success_timestamp_seconds{{{_SELECTOR}}}"
        f"[{_LATEST_INTERVAL}]))",
        "s",
        x=0,
        y=y,
        thresholds=[
            {"color": "green", "value": None},
            {"color": "orange", "value": 26 * _HOUR},
            {"color": "red", "value": 50 * _HOUR},
        ],
        legend=legend_var("backup"),
    )
    panel["gridPos"] = {"h": 4, "w": 24, "x": 0, "y": y}
    panel["options"] |= {"graphMode": "none", "textMode": "value_and_name"}
    return panel


def _failed_reports(grid_pos: dict[str, int]) -> dict[str, Any]:
    """
    Returns a table of the reports that failed in each backup's latest run, such as
    one source of a backup of each directory.
    """
    return table(
        "Failed reports",
        "The reports that failed in each backup's latest run, such as one directory "
        "of a backup of each directory. Empty when everything succeeded.",
        {
            "Result": "last_over_time("
            f"backupjob_report_success{{{_SELECTOR}}}[{_RUN_INTERVAL}]) == 0"
        },
        {"backup": "Backup", "report": "Report"},
        grid_pos,
        [column("Result", [value_mappings(_SUCCESS), color_text()])],
        sort_by="Backup",
    )


def _results_over_time(grid_pos: dict[str, int]) -> dict[str, Any]:
    """
    Returns a timeline of whether each backup's runs succeeded.
    """
    return {
        "type": "state-timeline",
        "title": "Results over time",
        "description": "Whether each backup's runs succeeded, from run to run.",
        "datasource": dict(DATASOURCE),
        "gridPos": grid_pos,
        "targets": [
            target(
                "max by (backup) (last_over_time("
                f"backupjob_operation_success{{{_SELECTOR}}}[{_RUN_INTERVAL}]))",
                legend=legend_var("backup"),
            )
        ],
        "fieldConfig": {
            "defaults": {
                "mappings": _success_mappings(),
                "color": {"mode": "thresholds"},
                "thresholds": {
                    "mode": "absolute",
                    "steps": [
                        {"color": "red", "value": None},
                        {"color": "green", "value": 1},
                    ],
                },
            },
            "overrides": [],
        },
        "options": {
            "showValue": "never",
            "mergeValues": True,
            "rowHeight": 0.8,
            "alignValue": "left",
            "legend": {
                "showLegend": False,
                "displayMode": "list",
                "placement": "bottom",
            },
            "tooltip": {"mode": "single", "sort": "none"},
        },
    }


def _by_backup(
    title: str,
    description: str,
    metric: str,
    unit: str,
    grid_pos: dict[str, int],
    stacked: bool,
) -> dict[str, Any]:
    """
    Returns a graph of each backup's latest value of metric, summed across its
    reports.
    """
    return _stepped(
        timeseries(
            title,
            description,
            [
                target(
                    f"sum by (backup) (last_over_time({metric}{{{_SELECTOR}}}"
                    f"[{_RUN_INTERVAL}]))",
                    legend=legend_var("backup"),
                )
            ],
            grid_pos,
            unit,
            stacked=stacked,
            fill_opacity=25 if stacked else 0,
        )
    )


def _stepped(panel: dict[str, Any]) -> dict[str, Any]:
    """
    Draws a graph's lines as steps, because each value holds from one run to the
    next.
    """
    panel["fieldConfig"]["defaults"]["custom"]["lineInterpolation"] = "stepAfter"
    return panel


def _changes_by_source(changes: str, grid_pos: dict[str, int]) -> dict[str, Any]:
    """
    Returns a table of how many files each backed-up directory changed.
    """
    return logs_table(
        "Changes by directory",
        "How many files each backed-up directory added, modified, and removed in the "
        "time range.",
        f"{changes} | stats by ({_BACKUP}, {_CWD}) count() as changes, "
        f'count() if ({_MODIFIER}:="{_ADDED}") as added, '
        f'count() if ({_MODIFIER}:="{_MODIFIED}") as modified, '
        f'count() if ({_MODIFIER}:="{_REMOVED}") as removed '
        "| sort by (changes desc)",
        {
            _BACKUP: "Backup",
            _CWD: "Directory",
            "changes": "Changes",
            "added": "Added",
            "modified": "Modified",
            "removed": "Removed",
        },
        ["changes", "added", "modified", "removed"],
        grid_pos,
        [],
        sort_by="Changes",
    )
