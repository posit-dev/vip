"""Tests for vip.clients.kubernetes -- the read-only Kubernetes probe client.

The ``kubernetes`` SDK is optional and no cluster is available, so the SDK
module and its API objects are replaced with fakes.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from vip.clients import kubernetes as k8s_client
from vip.clients.kubernetes import KubernetesClient


class _FakeConfigError(Exception):
    pass


def _fake_sdk(*, incluster_error: Exception | None = None) -> MagicMock:
    sdk = MagicMock(name="kubernetes")
    sdk.config.ConfigException = _FakeConfigError
    sdk.config.load_incluster_config.side_effect = incluster_error
    return sdk


def _node(name, *, ready, labels=None):
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels=labels),
        status=SimpleNamespace(
            conditions=[SimpleNamespace(type="Ready", status="True" if ready else "False")]
        ),
    )


def _pod(name, *, phase="Running", node="node-1", labels=None, limits=None, containers=True):
    resources = SimpleNamespace(limits=limits)
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels=labels),
        spec=SimpleNamespace(
            node_name=node,
            containers=[SimpleNamespace(resources=resources)] if containers else [],
        ),
        status=SimpleNamespace(phase=phase),
    )


@pytest.fixture
def sdk(monkeypatch) -> MagicMock:
    fake = _fake_sdk()
    monkeypatch.setattr(k8s_client, "_require_sdk", lambda: fake)
    return fake


@pytest.fixture
def client(sdk) -> KubernetesClient:
    return KubernetesClient(namespace="wb-ns")


class TestRequireSdk:
    def test_missing_sdk_raises_with_install_hint(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "kubernetes", None)
        with pytest.raises(
            RuntimeError, match=r"'kubernetes' package is required.*uv add kubernetes"
        ):
            k8s_client._require_sdk()

    def test_returns_module_when_importable(self, monkeypatch):
        fake = object()
        monkeypatch.setitem(sys.modules, "kubernetes", fake)
        assert k8s_client._require_sdk() is fake


class TestLoadConfig:
    def test_prefers_incluster_config(self, monkeypatch):
        sdk = _fake_sdk()
        monkeypatch.setattr(k8s_client, "_require_sdk", lambda: sdk)

        k8s_client._load_config()

        sdk.config.load_incluster_config.assert_called_once_with()
        sdk.config.load_kube_config.assert_not_called()

    def test_falls_back_to_kubeconfig_outside_cluster(self, monkeypatch):
        sdk = _fake_sdk(incluster_error=_FakeConfigError("not in cluster"))
        monkeypatch.setattr(k8s_client, "_require_sdk", lambda: sdk)

        k8s_client._load_config()

        sdk.config.load_kube_config.assert_called_once_with()

    def test_other_incluster_errors_are_not_swallowed(self, monkeypatch):
        sdk = _fake_sdk(incluster_error=OSError("boom"))
        monkeypatch.setattr(k8s_client, "_require_sdk", lambda: sdk)

        with pytest.raises(OSError, match="boom"):
            k8s_client._load_config()
        sdk.config.load_kube_config.assert_not_called()


class TestConstruction:
    def test_builds_core_and_apps_apis(self, sdk):
        KubernetesClient()

        sdk.config.load_incluster_config.assert_called_once_with()
        sdk.client.CoreV1Api.assert_called_once_with()
        sdk.client.AppsV1Api.assert_called_once_with()

    def test_default_namespace_is_posit_team(self, sdk):
        c = KubernetesClient()
        c._core.list_namespaced_pod.return_value.items = []

        c.running_session_pods()

        c._core.list_namespaced_pod.assert_called_once_with(
            namespace="posit-team", label_selector="app=rstudio"
        )


class TestNodeCount:
    def test_counts_only_ready_nodes(self, client):
        client._core.list_node.return_value.items = [
            _node("a", ready=True),
            _node("b", ready=False),
            _node("c", ready=True),
        ]
        assert client.node_count() == 2

    def test_node_without_conditions_is_not_ready(self, client):
        bare = SimpleNamespace(
            metadata=SimpleNamespace(name="x", labels=None),
            status=SimpleNamespace(conditions=None),
        )
        client._core.list_node.return_value.items = [bare]
        assert client.node_count() == 0

    def test_filters_by_agentpool_label(self, client):
        client._core.list_node.return_value.items = [
            _node("a", ready=True, labels={"agentpool": "cpu"}),
            _node("b", ready=True, labels={"agentpool": "gpu"}),
            _node("c", ready=False, labels={"agentpool": "cpu"}),
        ]
        assert client.node_count(node_pool_label="cpu") == 1

    def test_filters_by_gke_nodepool_label(self, client):
        client._core.list_node.return_value.items = [
            _node("a", ready=True, labels={"cloud.google.com/gke-nodepool": "pool-1"}),
            _node("b", ready=True, labels={"cloud.google.com/gke-nodepool": "pool-2"}),
        ]
        assert client.node_count(node_pool_label="pool-2") == 1

    def test_unlabelled_nodes_never_match_a_pool(self, client):
        client._core.list_node.return_value.items = [_node("a", ready=True, labels=None)]
        assert client.node_count(node_pool_label="cpu") == 0

    def test_no_nodes(self, client):
        client._core.list_node.return_value.items = []
        assert client.node_count() == 0


class TestRunningSessionPods:
    def test_returns_only_running_pods_with_metadata(self, client):
        client._core.list_namespaced_pod.return_value.items = [
            _pod("s1", node="n1", labels={"app": "rstudio", "user": "alice"}),
            _pod("s2", phase="Pending"),
            _pod("s3", node="n2", labels=None),
        ]

        pods = client.running_session_pods()

        assert pods == [
            {"name": "s1", "node": "n1", "labels": {"app": "rstudio", "user": "alice"}},
            {"name": "s3", "node": "n2", "labels": {}},
        ]

    def test_queries_namespace_with_custom_selector(self, client):
        client._core.list_namespaced_pod.return_value.items = []

        client.running_session_pods(label_selector="role=session")

        client._core.list_namespaced_pod.assert_called_once_with(
            namespace="wb-ns", label_selector="role=session"
        )


class TestPodNodePool:
    def test_resolves_pool_via_the_pods_node(self, client):
        client._core.read_namespaced_pod.return_value = _pod("s1", node="node-9")
        client._core.read_node.return_value = _node(
            "node-9", ready=True, labels={"agentpool": "gpu"}
        )

        assert client.pod_node_pool("s1") == "gpu"

        client._core.read_namespaced_pod.assert_called_once_with(name="s1", namespace="wb-ns")
        client._core.read_node.assert_called_once_with(name="node-9")

    def test_gke_label_used_when_no_agentpool(self, client):
        client._core.read_namespaced_pod.return_value = _pod("s1")
        client._core.read_node.return_value = _node(
            "node-1", ready=True, labels={"cloud.google.com/gke-nodepool": "pool-a"}
        )
        assert client.pod_node_pool("s1") == "pool-a"

    def test_agentpool_wins_over_gke_label(self, client):
        client._core.read_namespaced_pod.return_value = _pod("s1")
        client._core.read_node.return_value = _node(
            "node-1",
            ready=True,
            labels={"agentpool": "az", "cloud.google.com/gke-nodepool": "gke"},
        )
        assert client.pod_node_pool("s1") == "az"

    def test_empty_string_when_node_has_no_pool_label(self, client):
        client._core.read_namespaced_pod.return_value = _pod("s1")
        client._core.read_node.return_value = _node("node-1", ready=True, labels=None)
        assert client.pod_node_pool("s1") == ""


class TestResourceQuota:
    def test_returns_hard_limits_of_first_quota(self, client):
        first = SimpleNamespace(status=SimpleNamespace(hard={"cpu": "16", "memory": "64Gi"}))
        second = SimpleNamespace(status=SimpleNamespace(hard={"cpu": "1"}))
        client._core.list_namespaced_resource_quota.return_value.items = [first, second]

        assert client.resource_quota() == {"cpu": "16", "memory": "64Gi"}
        client._core.list_namespaced_resource_quota.assert_called_once_with(namespace="wb-ns")

    def test_empty_when_no_quota(self, client):
        client._core.list_namespaced_resource_quota.return_value.items = []
        assert client.resource_quota() == {}

    def test_empty_when_quota_has_no_hard_limits(self, client):
        quota = SimpleNamespace(status=SimpleNamespace(hard=None))
        client._core.list_namespaced_resource_quota.return_value.items = [quota]
        assert client.resource_quota() == {}


class TestPodResourceLimits:
    def test_returns_limits_of_first_container(self, client):
        client._core.read_namespaced_pod.return_value = _pod(
            "s1", limits={"cpu": "2", "memory": "4Gi"}
        )

        assert client.pod_resource_limits("s1") == {"cpu": "2", "memory": "4Gi"}
        client._core.read_namespaced_pod.assert_called_once_with(name="s1", namespace="wb-ns")

    def test_empty_when_no_limits_set(self, client):
        client._core.read_namespaced_pod.return_value = _pod("s1", limits=None)
        assert client.pod_resource_limits("s1") == {}

    def test_empty_when_pod_has_no_containers(self, client):
        client._core.read_namespaced_pod.return_value = _pod("s1", containers=False)
        assert client.pod_resource_limits("s1") == {}
