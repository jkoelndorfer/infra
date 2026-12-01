"""
projects.homelab.traefik.project
================================

This module contains the project definition for the homelab.traefik project.
"""

from pathlib import Path
from typing import Any

import pulumi_aws as aws
import pulumi_kubernetes as k8s
from pulumi_aws.iam import (
    GetPolicyDocumentStatementArgs as Statement,
    GetPolicyDocumentStatementConditionArgs as Condition,
)
from pulumi import export, InvokeOptions, ResourceOptions

from infralib import (
    DeploymentContext,
    DeploymentTarget,
    Environment,
    InfrastructureProject,
    InfrastructureStack,
)

from ...dns import DNSZonesProject
from ..kubernetes.network_policy import trusted_plus_peers
from ..kubernetes.resources import (
    helm_release,
    namespace,
)
from ..kubernetes.uid_gid import uid_gid
from ..kubernetes.volume import (
    HomelabBackingVolumeID,
    HomelabBackingVolumeAllocationArgs,
    HomelabKubernetesPersistentVolume,
    HomelabKubernetesPersistentVolumeArgs,
)
from .config import TraefikConfiguration as traefik_config
from .route import TraefikIngressRouteTLSDomain


def _metrics_service_name(release_name: str | None) -> str:
    """
    Returns the name of the metrics service that the chart creates for a release.
    """
    if release_name is None:
        raise ValueError("the Traefik Helm release has no name")
    return f"{release_name}-metrics"


class HomelabTraefikProject(InfrastructureProject):
    """
    Project that installs Traefik on the homelab Kubernetes cluster.
    """

    name = "homelab.traefik"
    service_name = "traefik"

    backing_volume_id: HomelabBackingVolumeID = "data0"

    chart_oci_uri = "oci://ghcr.io/traefik/helm/traefik"
    chart_version = "42.3.0"
    chart_sha256 = "de80db5ff49b72d040904a3e0bc11f631648dc421e2bd0ac5c888990be1400ca"

    data_path = Path("/data")

    metrics_port = 9100
    """
    The port that Traefik serves Prometheus metrics on, through its metrics
    entrypoint and the chart's metrics service.
    """

    # The labels of the pods that scrape the metrics, and of their namespaces. These
    # are homelab.monitoring's VictoriaMetrics pods, in each of its environments.
    # They are spelled out because homelab.monitoring depends on this project.
    metrics_scraper_namespace_labels = {"local/name": "monitoring"}
    metrics_scraper_pod_labels = {"service-name": "victoriametrics"}

    # The labels of the namespaces whose pods may reach the entrypoints from inside
    # the cluster, in addition to trusted+. These are homelab.backup's, in each of
    # its environments, whose pods push metrics through Traefik and may use other
    # services' APIs. They are spelled out because homelab.backup depends on this
    # project.
    cluster_client_namespace_labels = [{"local/name": "backup"}]

    # The label the chart gives Traefik's pods.
    pod_labels = {"app.kubernetes.io/name": "traefik"}

    @classmethod
    def dependencies(cls, target: DeploymentTarget) -> list[InfrastructureStack]:
        return [
            DNSZonesProject.stack(DeploymentTarget(Environment.PROD, None)),
        ]

    @classmethod
    def deployment_targets(cls) -> list[DeploymentTarget]:
        # Traefik cannot be installed multiple times on one Kubernetes cluster,
        # so only prod is permitted here.
        return [
            DeploymentTarget(Environment.PROD, None),
        ]

    @classmethod
    def metrics_target(cls, dctx: DeploymentContext) -> str:
        """
        Returns the in-cluster host:port that Traefik's Prometheus metrics are
        scraped from.
        """
        # NOTE: This output exists only once this stack has been up'd with the
        # metrics service enabled.
        outputs = dctx.outputs(cls.stack(DeploymentTarget(Environment.PROD, None)))
        svc = outputs["metrics_service"].value
        return f"{svc['name']}.{svc['namespace']}.svc:{svc['port']}"

    def pulumi_program(self) -> None:
        homelab_domain = self.dctx.config.domains["homelab"]
        homelab_domain_fqdn = homelab_domain.domain_for(self.dctx.target)
        self.homelab_zone, self.dns_provider = DNSZonesProject.lookup_zone(
            self.dctx,
            homelab_domain_fqdn,
        )
        k8s_provider = self.dctx.provider_factory.kubernetes_provider()
        self.default_ropts = ResourceOptions(provider=k8s_provider)
        self.ns_name, self.ns = namespace(
            "namespace",
            self.dctx.target.environment,
            self.service_name,
            opts=self.default_ropts,
        )
        self._configure_dns_update_credentials()
        self._configure_kubernetes_volume()

        release = helm_release(
            "traefik",
            oci_uri=self.chart_oci_uri,
            version=self.chart_version,
            sha256=self.chart_sha256,
            namespace=self.ns_name,
            values=self._traefik_chart_values(),
            opts=self.default_ropts,
        )
        self._provision_ingress_policies()

        # The chart names the metrics service after the release.
        export(
            "metrics_service",
            {
                "namespace": self.ns_name,
                "name": release.name.apply(_metrics_service_name),
                "port": self.metrics_port,
            },
        )

    def _configure_dns_update_credentials(self) -> None:
        """
        Configures cloud provider credentials used by Traefik to update DNS
        records for ACME DNS certificate issuance.
        """
        dns_ropts = ResourceOptions(provider=self.dns_provider)
        dns_update_policy = aws.iam.get_policy_document_output(
            statements=[
                Statement(
                    sid="AllowDNSChallengeRecordManagement",
                    effect="Allow",
                    actions=["route53:ChangeResourceRecordSets"],
                    resources=[
                        self.homelab_zone.arn,
                    ],
                    conditions=[
                        Condition(
                            variable="route53:ChangeResourceRecordSetsNormalizedRecordNames",
                            test="ForAllValues:StringLike",
                            values=[
                                f"_acme-challenge.{self.homelab_zone.name}",
                                f"_acme-challenge.*.{self.homelab_zone.name}",
                            ],
                        ),
                        Condition(
                            variable="route53:ChangeResourceRecordSetsRecordTypes",
                            test="ForAllValues:StringEquals",
                            values=[
                                "CNAME",
                                "TXT",
                            ],
                        ),
                    ],
                ),
                Statement(
                    sid="AllowDNSZoneRead",
                    effect="Allow",
                    actions=["route53:ListResourceRecordSets"],
                    resources=[
                        self.homelab_zone.arn,
                    ],
                ),
                Statement(
                    sid="AllowDNSGetChange",
                    effect="Allow",
                    actions=["route53:GetChange"],
                    resources=["*"],
                ),
            ],
            opts=InvokeOptions(provider=self.dns_provider),
        )
        policy = aws.iam.Policy(
            "acme_dns_update",
            name="HomelabDNSChallengeAccess",
            path="/homelab/",
            description="Grants access to perform ACME DNS challenges in the homelab zone.",
            policy=dns_update_policy.json,
            opts=dns_ropts,
        )
        self.traefik_user = aws.iam.User(
            "acme_dns_update",
            name="traefik",
            path="/homelab/",
            opts=dns_ropts,
        )
        self.traefik_user_key = aws.iam.AccessKey(
            "acme_dns_update",
            user=self.traefik_user.name,
            opts=dns_ropts,
        )
        self.traefik_dns_update_secret = k8s.core.v1.Secret(
            "acme_dns_update_secret",
            metadata=k8s.meta.v1.ObjectMetaArgs(
                namespace=self.ns_name,
                name="acme-dns-update",
            ),
            string_data={
                "aws_access_key_id": self.traefik_user_key.id,
                "aws_secret_access_key": self.traefik_user_key.secret,
            },
            opts=self.default_ropts,
        )
        aws.iam.UserPolicyAttachment(
            "acme_dns_update",
            user=self.traefik_user.name,
            policy_arn=policy.arn,
            opts=dns_ropts,
        )

    def _configure_kubernetes_volume(self) -> None:
        """
        Configures the Kubernetes volume for Traefik.
        """
        self.data_volume = HomelabKubernetesPersistentVolume(
            "volume",
            args=HomelabKubernetesPersistentVolumeArgs(
                basename="data",
                namespace=self.ns_name,
                backing_volume=HomelabBackingVolumeAllocationArgs(
                    backing_volume_id="data0",
                    storage="128Mi",
                    user=uid_gid(self.dctx.target.environment, "traefik"),
                    group=uid_gid(self.dctx.target.environment, "traefik"),
                    mode="0700",
                ),
                access_modes=["ReadWriteOnce"],
            ),
            dctx=self.dctx,
            opts=self.default_ropts,
        )

    def _provision_ingress_policies(self) -> None:
        """
        Provisions the policies that admit trusted+ clients and the pods of
        cluster_client_namespace_labels' namespaces to the entrypoints, and only the
        scrapers to the metrics. Selecting Traefik's pods isolates them, so
        these are all the ingress they accept.
        """
        pod_selector = k8s.meta.v1.LabelSelectorArgs(match_labels=self.pod_labels)

        # The chart names each container port after its entrypoint.
        k8s.networking.v1.NetworkPolicy(
            "entrypoints",
            metadata=k8s.meta.v1.ObjectMetaArgs(
                namespace=self.ns_name,
                name="entrypoints",
            ),
            spec=k8s.networking.v1.NetworkPolicySpecArgs(
                pod_selector=pod_selector,
                policy_types=["Ingress"],
                ingress=[
                    k8s.networking.v1.NetworkPolicyIngressRuleArgs(
                        from_=[
                            *trusted_plus_peers(self.dctx.config.homelab.network),
                            # Traffic from pods to Traefik's load balancer address
                            # is routed to Traefik's pods inside the cluster, so it
                            # keeps the pod's address, which trusted+ never matches.
                            *[
                                k8s.networking.v1.NetworkPolicyPeerArgs(
                                    namespace_selector=k8s.meta.v1.LabelSelectorArgs(
                                        match_labels=labels,
                                    ),
                                )
                                for labels in self.cluster_client_namespace_labels
                            ],
                        ],
                        ports=[
                            k8s.networking.v1.NetworkPolicyPortArgs(
                                port=entrypoint,
                                protocol="TCP",
                            )
                            for entrypoint in [
                                traefik_config.insecure_entrypoint,
                                traefik_config.secure_entrypoint,
                            ]
                        ],
                    ),
                ],
            ),
            opts=self.default_ropts,
        )

        # The metrics are not authenticated.
        k8s.networking.v1.NetworkPolicy(
            "metrics",
            metadata=k8s.meta.v1.ObjectMetaArgs(
                namespace=self.ns_name,
                name="metrics",
            ),
            spec=k8s.networking.v1.NetworkPolicySpecArgs(
                pod_selector=pod_selector,
                policy_types=["Ingress"],
                ingress=[
                    k8s.networking.v1.NetworkPolicyIngressRuleArgs(
                        from_=[
                            k8s.networking.v1.NetworkPolicyPeerArgs(
                                namespace_selector=k8s.meta.v1.LabelSelectorArgs(
                                    match_labels=self.metrics_scraper_namespace_labels,
                                ),
                                pod_selector=k8s.meta.v1.LabelSelectorArgs(
                                    match_labels=self.metrics_scraper_pod_labels,
                                ),
                            )
                        ],
                        ports=[
                            k8s.networking.v1.NetworkPolicyPortArgs(
                                port=self.metrics_port,
                                protocol="TCP",
                            ),
                        ],
                    ),
                ],
            ),
            opts=self.default_ropts,
        )

    def _traefik_chart_values(self) -> dict[str, Any]:
        """
        Returns the chart values for Traefik.
        """
        homelab_domain = self.dctx.config.domains["homelab"]
        homelab_domain_fqdn = homelab_domain.domain_for(self.dctx.target)
        ports = self.dctx.config.homelab.network.ports

        cert_resolver_defn = {
            "acme": {
                "email": f"acme@{homelab_domain_fqdn}",
                "storage": str(self.data_path / "acme.json"),
                # Traefik uses Lego [1, 2] for ACME. Traefik refers us to
                # Lego's list of DNS challenge providers [3].
                #
                # [1]: https://doc.traefik.io/traefik/reference/install-configuration/tls/certificate-resolvers/acme/#dnschallenge
                # [2]: https://go-acme.github.io/lego/
                # [3]: https://go-acme.github.io/lego/dns/index.html
                "dnsChallenge": {
                    # https://go-acme.github.io/lego/dns/route53/
                    #
                    # Environment variables are set in env below.
                    "provider": "route53",
                    "resolvers": [
                        "8.8.8.8",
                        "8.8.4.4",
                    ],
                },
            },
        }

        return {
            "api": {
                "dashboard": True,
                "insecure": False,
            },
            # The chart enables Prometheus metrics on the internal metrics
            # entrypoint by default. That entrypoint is not exposed outside the
            # cluster.
            "metrics": {
                "prometheus": {
                    "addRoutersLabels": True,
                    "service": {
                        "enabled": True,
                    },
                },
            },
            "certificatesResolvers": {
                traefik_config.cert_resolver: cert_resolver_defn,
                "gcp": cert_resolver_defn,
            },
            "env": [
                {
                    "name": "AWS_ACCESS_KEY_ID",
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": self.traefik_dns_update_secret.metadata["name"],
                            "key": "aws_access_key_id",
                        }
                    },
                },
                {
                    "name": "AWS_SECRET_ACCESS_KEY",
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": self.traefik_dns_update_secret.metadata["name"],
                            "key": "aws_secret_access_key",
                        }
                    },
                },
                {
                    "name": "AWS_HOSTED_ZONE_ID",
                    "value": self.homelab_zone.zone_id,
                },
                {
                    "name": "AWS_REGION",
                    "value": self.dctx.config.aws_organization.preferred_region,
                },
            ],
            "persistence": {
                "enabled": True,
                "name": "data",
                "path": str(self.data_path),
                "existingClaim": self.data_volume.pvc.name,
            },
            "podSecurityContext": {
                "runAsUser": uid_gid(self.dctx.target.environment, "traefik"),
                "runAsGroup": uid_gid(self.dctx.target.environment, "traefik"),
            },
            "ports": {
                "metrics": {
                    "port": self.metrics_port,
                },
                traefik_config.insecure_entrypoint: {
                    "port": 8888,
                    "exposedPort": ports.http,
                    "http": {
                        "redirections": {
                            "entryPoint": {
                                "to": traefik_config.secure_entrypoint,
                                "scheme": "https",
                                "permanent": True,
                            },
                        },
                    },
                },
                traefik_config.secure_entrypoint: {
                    "port": 8443,
                    "exposedPort": ports.https,
                    "asDefault": True,
                    "http": {
                        "tls": {
                            "enabled": True,
                            "certResolver": traefik_config.cert_resolver,
                            # Request the wildcards up front so that they do
                            # not depend on any route existing. This one
                            # Traefik serves every environment's services.
                            # Each environment gets its own entry so that it
                            # matches the domain that environment's routes
                            # request.
                            "domains": [
                                TraefikIngressRouteTLSDomain.wildcard(
                                    homelab_domain.domain_for(DeploymentTarget(e, None))
                                ).to_spec()
                                for e in [Environment.PROD, Environment.DEV]
                            ],
                        },
                    },
                },
            },
            # Clients arrive through ServiceLB, which keeps their addresses for the
            # entrypoints policy only if traffic stays on the node it arrived at [1].
            #
            # [1]: https://docs.k3s.io/networking/networking-services
            "service": {
                "spec": {
                    "externalTrafficPolicy": "Local",
                },
            },
            "providers": {
                "kubernetesCRD": {
                    "safeNaming": True,
                }
            },
            "tlsOptions": {
                "default": {
                    "sniStrict": True,
                },
            },
        }
