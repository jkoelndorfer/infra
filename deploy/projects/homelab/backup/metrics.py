"""
projects.homelab.backup.metrics
===============================

This module provisions the credentials that backups push their metrics with, to
the prod VictoriaMetrics, which homelab.monitoring provisions. Every environment
pushes to prod, because the dev monitoring stack is not normally deployed. Each
sample is labeled with the environment that pushed it, so that dev and prod
backups of the same name remain distinct.
"""

from urllib.parse import urlencode

from pulumi import Input, ResourceOptions
import pulumi_kubernetes as k8s

from infralib import DeploymentContext, DeploymentTarget, Environment

from ..monitoring import HomelabMonitoringProject

METRICS_PUSH_SECRET = "metrics-push"
"""
The name of the secret that holds the push URL, username, and password.
"""


def provision_metrics_push_secret(
    dctx: DeploymentContext,
    namespace_name: Input[str],
    k8s_opts: ResourceOptions,
) -> k8s.core.v1.Secret:
    """
    Provisions the secret that backups read their metrics push credentials from.
    Its URL has VictoriaMetrics add an environment label to every sample that is
    pushed to it [1].

    [1]: https://docs.victoriametrics.com/victoriametrics/#how-to-import-data-in-prometheus-exposition-format
    """
    push = HomelabMonitoringProject.push_credentials(
        dctx, DeploymentTarget(Environment.PROD, None)
    )
    extra_label = urlencode({"extra_label": f"environment={dctx.target.environment}"})
    return k8s.core.v1.Secret(
        "metrics_push",
        metadata=k8s.meta.v1.ObjectMetaArgs(
            namespace=namespace_name,
            name=METRICS_PUSH_SECRET,
        ),
        string_data={
            "url": f"{push.import_prometheus_url}?{extra_label}",
            "username": push.username,
            "password": push.password,
        },
        opts=k8s_opts,
    )
