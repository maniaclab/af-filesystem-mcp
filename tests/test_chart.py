"""Render the Helm chart with `helm template` and check its NetworkPolicy.

The backend runs each request as whatever uid the broker identity token names,
so the network boundary admitting only the broker is part of its security
model (af-mcp-platform MCP design rule Z4), not an optional extra. These tests
render the real chart with the real `helm` binary from the pixi test
environments.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parent.parent / "charts" / "af-filesystem-mcp"
CI_VALUES = CHART_DIR / "ci" / "broker-values.yaml"
BROKER_POD_LABELS = {
    "app.kubernetes.io/name": "af-mcp-platform",
    "app.kubernetes.io/component": "broker",
}


def render(*set_args: str) -> list[dict[str, Any]]:
    """Render the chart with the CI values plus `--set` overrides; return every document."""
    helm = shutil.which("helm")
    assert helm is not None, "helm must be on PATH (pixi test environments ship it)"
    cmd = [helm, "template", "smoke", str(CHART_DIR), "-f", str(CI_VALUES)]
    for arg in set_args:
        cmd += ["--set", arg]
    result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def network_policies(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the NetworkPolicy documents among the rendered ones."""
    return [doc for doc in docs if doc["kind"] == "NetworkPolicy"]


def deployment(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the single rendered Deployment."""
    (found,) = [doc for doc in docs if doc["kind"] == "Deployment"]
    return found


def test_networkpolicy_rendered_by_default() -> None:
    docs = render()
    (policy,) = network_policies(docs)
    spec = policy["spec"]

    assert (
        spec["podSelector"]["matchLabels"]
        == (deployment(docs)["spec"]["selector"]["matchLabels"])
    )
    assert spec["policyTypes"] == ["Ingress", "Egress"]

    (ingress,) = spec["ingress"]
    assert ingress["from"] == [{"podSelector": {"matchLabels": BROKER_POD_LABELS}}]
    assert ingress["ports"] == [{"protocol": "TCP", "port": 8000}]


def test_networkpolicy_egress_dns_broker_jwks_and_https() -> None:
    (policy,) = network_policies(render())
    egress = policy["spec"]["egress"]

    assert {
        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]
    } in egress
    assert {
        "to": [{"podSelector": {"matchLabels": BROKER_POD_LABELS}}],
        "ports": [{"protocol": "TCP", "port": 8080}],
    } in egress
    assert {"ports": [{"protocol": "TCP", "port": 443}]} in egress
    assert len(egress) == 3


def test_networkpolicy_ingress_port_follows_server_port() -> None:
    docs = render("server.port=9000")
    (policy,) = network_policies(docs)
    (container,) = deployment(docs)["spec"]["template"]["spec"]["containers"]

    assert container["ports"][0]["containerPort"] == 9000
    assert policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 9000}]


def test_networkpolicy_disabled() -> None:
    assert network_policies(render("networkPolicy.enabled=false")) == []


@pytest.mark.parametrize(
    ("set_args", "expected_peer"),
    [
        pytest.param(
            (
                "networkPolicy.broker.namespaceSelector.matchLabels.kubernetes\\.io/metadata\\.name=mcp",
            ),
            {
                "podSelector": {"matchLabels": BROKER_POD_LABELS},
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "mcp"}
                },
            },
            id="namespace-selector",
        ),
        pytest.param(
            (
                "networkPolicy.broker.podSelector.matchLabels.app\\.kubernetes\\.io/instance=prod",
            ),
            {
                "podSelector": {
                    "matchLabels": {
                        **BROKER_POD_LABELS,
                        "app.kubernetes.io/instance": "prod",
                    }
                }
            },
            id="extra-pod-selector-label",
        ),
    ],
)
def test_networkpolicy_broker_peer(
    set_args: tuple[str, ...], expected_peer: dict[str, Any]
) -> None:
    (policy,) = network_policies(render(*set_args))
    spec = policy["spec"]

    assert spec["ingress"][0]["from"] == [expected_peer]
    jwks_rule = next(rule for rule in spec["egress"] if "to" in rule)
    assert jwks_rule["to"] == [expected_peer]


def test_networkpolicy_broker_jwks_port() -> None:
    (policy,) = network_policies(render("networkPolicy.broker.jwksPort=9443"))
    jwks_rule = next(rule for rule in policy["spec"]["egress"] if "to" in rule)

    assert jwks_rule["ports"] == [{"protocol": "TCP", "port": 9443}]
