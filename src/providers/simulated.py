from __future__ import annotations

from dataclasses import asdict

from src.providers.interfaces import ClusterProvider, CostProvider
from src.providers.types import (
    ContainerStatusRecord,
    DeploymentRecord,
    HPARecord,
    NamespaceEventRecord,
    NodeRecord,
    PodRecord,
)

SIM_NODES = [
    NodeRecord(name="node-a", allocatable_cpu_millicores=4000, allocatable_memory_mib=16384, hourly_cost_usd=0.19),
    NodeRecord(name="node-b", allocatable_cpu_millicores=4000, allocatable_memory_mib=16384, hourly_cost_usd=0.19),
]

SIM_DEPLOYMENTS = [
    DeploymentRecord(
        namespace="staging",
        name="checkout-api",
        cpu_request_millicores=4000,
        memory_request_mib=2048,
        cpu_limit_millicores=4000,
        memory_limit_mib=3072,
        avg_cpu_usage_millicores=180,
        avg_memory_usage_mib=320,
        replicas=2,
    ),
    DeploymentRecord(
        namespace="payments-staging",
        name="ledger-worker",
        cpu_request_millicores=500,
        memory_request_mib=256,
        cpu_limit_millicores=1000,
        memory_limit_mib=512,
        avg_cpu_usage_millicores=420,
        avg_memory_usage_mib=740,
        replicas=1,
    ),
    DeploymentRecord(
        namespace="staging",
        name="analytics-cron",
        cpu_request_millicores=800,
        memory_request_mib=1024,
        cpu_limit_millicores=1000,
        memory_limit_mib=1024,
        avg_cpu_usage_millicores=12,
        avg_memory_usage_mib=38,
        replicas=1,
    ),
]

SIM_PODS = [
    PodRecord(
        namespace="staging",
        pod_name="checkout-api-7d9f",
        workload="checkout-api",
        phase="Running",
        reason="",
        container_statuses=[ContainerStatusRecord(name="checkout-api", restart_count=1, reason="Running")],
    ),
    PodRecord(
        namespace="payments-staging",
        pod_name="ledger-worker-99b",
        workload="ledger-worker",
        phase="Running",
        reason="CrashLoopBackOff",
        container_statuses=[ContainerStatusRecord(name="ledger-worker", restart_count=12, reason="OOMKilled")],
    ),
    PodRecord(
        namespace="staging",
        pod_name="analytics-cron-6c1a",
        workload="analytics-cron",
        phase="Running",
        reason="",
        container_statuses=[ContainerStatusRecord(name="analytics-cron", restart_count=0, reason="Running")],
    ),
]

SIM_EVENTS = {
    "payments-staging": [
        NamespaceEventRecord(
            namespace="payments-staging",
            type="Warning",
            reason="BackOff",
            message="Back-off restarting failed container ledger-worker in pod ledger-worker-99b",
        ),
        NamespaceEventRecord(
            namespace="payments-staging",
            type="Warning",
            reason="OOMKilled",
            message="Container ledger-worker was OOMKilled after reaching 512Mi memory limit",
        ),
    ],
    "staging": [
        NamespaceEventRecord(
            namespace="staging",
            type="Normal",
            reason="ScalingReplicaSet",
            message="Scaled replica set checkout-api-7d9f to 2",
        )
    ],
}

SIM_HPAS = [
    HPARecord(
        namespace="staging",
        name="checkout-api",
        min_replicas=2,
        max_replicas=6,
        current_replicas=2,
        target_cpu_utilization_pct=65,
    )
]

SIM_LOGS = {
    ("payments-staging", "ledger-worker-99b"): "FATAL: worker exceeded memory limit 512Mi; process killed with OOMKilled",
    ("staging", "checkout-api-7d9f"): "INFO serving requests; avg cpu 180m",
}


class SimulatedClusterProvider(ClusterProvider):
    def list_pods(self, namespace: str | None = None) -> list[PodRecord]:
        return [p for p in SIM_PODS if namespace in (None, "all", p.namespace)]

    def get_pod_logs(self, namespace: str, pod_name: str, tail_lines: int = 50) -> str:
        return SIM_LOGS.get((namespace, pod_name), "No logs found for requested pod")

    def list_namespace_events(self, namespace: str) -> list[NamespaceEventRecord]:
        return list(SIM_EVENTS.get(namespace, []))

    def list_deployments(self, namespace: str | None = None) -> list[DeploymentRecord]:
        return [d for d in SIM_DEPLOYMENTS if namespace in (None, "all", d.namespace)]

    def list_hpas(self, namespace: str | None = None) -> list[HPARecord]:
        return [h for h in SIM_HPAS if namespace in (None, "all", h.namespace)]

    def list_nodes(self) -> list[NodeRecord]:
        return list(SIM_NODES)

    def get_deployment_containers(self, namespace: str, name: str) -> list[dict] | None:
        for d in SIM_DEPLOYMENTS:
            if d.namespace == namespace and d.name == name:
                return [
                    {
                        "name": name,
                        "resources": {
                            "requests": {"cpu": f"{d.cpu_request_millicores}m", "memory": f"{d.memory_request_mib}Mi"},
                            "limits": {"cpu": f"{d.cpu_limit_millicores}m", "memory": f"{d.memory_limit_mib}Mi"},
                        },
                    }
                ]
        return None

    def list_revisions(self, namespace: str, name: str) -> list[dict]:
        return []

    def argo_app(self, namespace: str, name: str) -> str | None:
        return None

    def rollout_status(self, namespace: str, name: str) -> tuple[int, bool]:
        return 1, False

    def apply_container_patch(self, namespace: str, name: str, container: str, changes: dict) -> None:
        raise NotImplementedError("The simulated cluster is read-only")


class SimulatedCostProvider(CostProvider):
    def __init__(self, cluster: ClusterProvider | None = None):
        self._cluster = cluster or SimulatedClusterProvider()

    def namespace_allocation_spend(self, namespace: str) -> dict:
        workloads = [d for d in self._cluster.list_deployments(namespace) if d.namespace == namespace]
        total_hourly = sum(self._workload_hourly_cost(d) for d in workloads)
        idle = sum(self._workload_idle_hourly(d) for d in workloads)
        return {
            "namespace": namespace,
            "hourly_cost_usd": round(total_hourly, 4),
            "monthly_cost_usd": round(total_hourly * 730, 2),
            "idle_hourly_waste_usd": round(idle, 4),
            "idle_monthly_waste_usd": round(idle * 730, 2),
        }

    def workload_monthly_cost(self, namespace: str, workload: str) -> dict:
        dep = next(d for d in self._cluster.list_deployments(namespace) if d.namespace == namespace and d.name == workload)
        hourly = self._workload_hourly_cost(dep)
        idle_hourly = self._workload_idle_hourly(dep)
        return {
            "namespace": namespace,
            "workload": workload,
            "hourly_cost_usd": round(hourly, 4),
            "monthly_cost_usd": round(hourly * 730, 2),
            "idle_hourly_waste_usd": round(idle_hourly, 4),
            "idle_monthly_waste_usd": round(idle_hourly * 730, 2),
        }

    def idle_waste(self, namespace: str | None = None) -> dict:
        deployments = self._cluster.list_deployments(namespace)
        idle_cpu = 0
        idle_mem = 0
        idle_hourly = 0.0
        for d in deployments:
            idle_cpu += max(d.cpu_request_millicores - d.avg_cpu_usage_millicores, 0)
            idle_mem += max(d.memory_request_mib - d.avg_memory_usage_mib, 0)
            idle_hourly += self._workload_idle_hourly(d)
        return {
            "namespace": namespace or "all",
            "idle_cpu_millicores": idle_cpu,
            "idle_memory_mib": idle_mem,
            "idle_hourly_waste_usd": round(idle_hourly, 4),
            "idle_monthly_waste_usd": round(idle_hourly * 730, 2),
        }

    def node_hourly_cost(self, node_name: str | None = None) -> dict:
        nodes = self._cluster.list_nodes()
        if node_name:
            nodes = [n for n in nodes if n.name == node_name]
        total = sum(n.hourly_cost_usd for n in nodes)
        return {
            "node": node_name or "all",
            "hourly_cost_usd": round(total, 4),
            "monthly_cost_usd": round(total * 730, 2),
            "nodes": [asdict(n) for n in nodes],
        }

    @staticmethod
    def _workload_hourly_cost(dep: DeploymentRecord) -> float:
        cpu_vcpu = dep.cpu_request_millicores / 1000
        mem_gib = dep.memory_request_mib / 1024
        return (cpu_vcpu * 0.03 + mem_gib * 0.004) * dep.replicas

    @staticmethod
    def _workload_idle_hourly(dep: DeploymentRecord) -> float:
        idle_cpu = max(dep.cpu_request_millicores - dep.avg_cpu_usage_millicores, 0) / 1000
        idle_mem = max(dep.memory_request_mib - dep.avg_memory_usage_mib, 0) / 1024
        return (idle_cpu * 0.03 + idle_mem * 0.004) * dep.replicas
