from __future__ import annotations

from typing import Protocol

from src.providers.types import DeploymentRecord, HPARecord, NamespaceEventRecord, NodeRecord, PodRecord


class ClusterProvider(Protocol):
    def list_pods(self, namespace: str | None = None) -> list[PodRecord]: ...

    def get_pod_logs(self, namespace: str, pod_name: str, tail_lines: int = 50) -> str: ...

    def list_namespace_events(self, namespace: str) -> list[NamespaceEventRecord]: ...

    def list_deployments(self, namespace: str | None = None) -> list[DeploymentRecord]: ...

    def list_hpas(self, namespace: str | None = None) -> list[HPARecord]: ...

    def list_nodes(self) -> list[NodeRecord]: ...

    def get_deployment_containers(self, namespace: str, name: str) -> list[dict] | None:
        """Current container specs (plain dicts) of a Deployment, or None if absent."""
        ...

    def list_revisions(self, namespace: str, name: str) -> list[dict]:
        """Rollout history newest first: [{"revision": int, "containers": [dict, ...]}]."""
        ...

    def argo_app(self, namespace: str, name: str) -> str | None:
        """Name of the Argo CD Application tracking this Deployment, if any."""
        ...

    def rollout_status(self, namespace: str, name: str) -> tuple[int, bool]:
        """(metadata.generation, rollout complete) of a Deployment. Complete means the controller
        has observed that generation and all replicas are updated and ready."""
        ...

    def apply_container_patch(self, namespace: str, name: str, container: str, changes: dict) -> None:
        """Write path used only by the explicit auto-heal policy."""
        ...


class CostProvider(Protocol):
    def namespace_allocation_spend(self, namespace: str) -> dict: ...

    def workload_monthly_cost(self, namespace: str, workload: str) -> dict: ...

    def idle_waste(self, namespace: str | None = None) -> dict: ...

    def node_hourly_cost(self, node_name: str | None = None) -> dict: ...
