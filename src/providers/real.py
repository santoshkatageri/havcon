from __future__ import annotations

import json
import logging
from urllib.parse import urlencode
from urllib.request import urlopen

from kubernetes import client as k8s_client
from kubernetes import config as k8s_config

from src.config import settings
from src.providers.interfaces import ClusterProvider, CostProvider
from src.providers.types import (
    ContainerStatusRecord,
    DeploymentRecord,
    HPARecord,
    NamespaceEventRecord,
    NodeRecord,
    PodRecord,
)

logger = logging.getLogger(__name__)


class KubernetesClusterProvider(ClusterProvider):
    def __init__(self):
        try:
            k8s_config.load_incluster_config()
        except Exception:
            k8s_config.load_kube_config()
        self.core = k8s_client.CoreV1Api()
        self.apps = k8s_client.AppsV1Api()
        self.autoscaling = k8s_client.AutoscalingV2Api()

    def list_pods(self, namespace: str | None = None) -> list[PodRecord]:
        response = self.core.list_pod_for_all_namespaces(watch=False) if namespace in (None, "all") else self.core.list_namespaced_pod(namespace=namespace, watch=False)
        pods: list[PodRecord] = []
        for p in response.items:
            statuses = []
            for s in p.status.container_statuses or []:
                reason = "Running"
                if s.state and s.state.waiting and s.state.waiting.reason:
                    reason = s.state.waiting.reason
                elif s.last_state and s.last_state.terminated and s.last_state.terminated.reason:
                    reason = s.last_state.terminated.reason
                statuses.append(ContainerStatusRecord(name=s.name, restart_count=s.restart_count or 0, reason=reason))
            workload = p.metadata.labels.get("app") if p.metadata.labels else p.metadata.name
            pods.append(
                PodRecord(
                    namespace=p.metadata.namespace,
                    pod_name=p.metadata.name,
                    workload=workload,
                    phase=p.status.phase,
                    reason=(p.status.reason or ""),
                    container_statuses=statuses,
                )
            )
        return pods

    def get_pod_logs(self, namespace: str, pod_name: str, tail_lines: int = 50) -> str:
        return self.core.read_namespaced_pod_log(name=pod_name, namespace=namespace, tail_lines=tail_lines)

    def list_namespace_events(self, namespace: str) -> list[NamespaceEventRecord]:
        events = self.core.list_namespaced_event(namespace=namespace).items
        return [
            NamespaceEventRecord(namespace=namespace, type=e.type or "", reason=e.reason or "", message=e.message or "")
            for e in events
        ]

    def list_deployments(self, namespace: str | None = None) -> list[DeploymentRecord]:
        response = self.apps.list_deployment_for_all_namespaces(watch=False) if namespace in (None, "all") else self.apps.list_namespaced_deployment(namespace=namespace, watch=False)
        records: list[DeploymentRecord] = []
        for d in response.items:
            c = d.spec.template.spec.containers[0] if d.spec.template.spec.containers else None
            req = c.resources.requests or {} if c and c.resources else {}
            lim = c.resources.limits or {} if c and c.resources else {}
            cpu_req = _parse_cpu_millicores(req.get("cpu", "0"))
            mem_req = _parse_mem_mib(req.get("memory", "0Mi"))
            cpu_lim = _parse_cpu_millicores(lim.get("cpu", "0"))
            mem_lim = _parse_mem_mib(lim.get("memory", "0Mi"))
            records.append(
                DeploymentRecord(
                    namespace=d.metadata.namespace,
                    name=d.metadata.name,
                    cpu_request_millicores=cpu_req,
                    memory_request_mib=mem_req,
                    cpu_limit_millicores=cpu_lim,
                    memory_limit_mib=mem_lim,
                    avg_cpu_usage_millicores=0,
                    avg_memory_usage_mib=0,
                    replicas=d.spec.replicas or 1,
                )
            )
        return records

    def list_hpas(self, namespace: str | None = None) -> list[HPARecord]:
        response = self.autoscaling.list_horizontal_pod_autoscaler_for_all_namespaces() if namespace in (None, "all") else self.autoscaling.list_namespaced_horizontal_pod_autoscaler(namespace=namespace)
        out: list[HPARecord] = []
        for h in response.items:
            target = 70
            metrics = h.spec.metrics or []
            for metric in metrics:
                if metric.type == "Resource" and metric.resource and metric.resource.name == "cpu":
                    target = metric.resource.target.average_utilization or target
            out.append(
                HPARecord(
                    namespace=h.metadata.namespace,
                    name=h.metadata.name,
                    min_replicas=h.spec.min_replicas or 1,
                    max_replicas=h.spec.max_replicas,
                    current_replicas=h.status.current_replicas or 0,
                    target_cpu_utilization_pct=target,
                )
            )
        return out

    def list_nodes(self) -> list[NodeRecord]:
        nodes = self.core.list_node().items
        out: list[NodeRecord] = []
        for n in nodes:
            alloc = n.status.allocatable or {}
            out.append(
                NodeRecord(
                    name=n.metadata.name,
                    allocatable_cpu_millicores=_parse_cpu_millicores(alloc.get("cpu", "0")),
                    allocatable_memory_mib=_parse_mem_mib(alloc.get("memory", "0Mi")),
                    hourly_cost_usd=0.0,
                )
            )
        return out


class OpenCostProvider(CostProvider):
    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or settings.opencost_api_url).rstrip("/")

    def namespace_allocation_spend(self, namespace: str) -> dict:
        payload = self._query("/allocation", {"window": "30d", "aggregate": "namespace"})
        data = payload.get("data", {})
        alloc = data.get(f"namespace/{namespace}", {})
        total = float(alloc.get("totalCost", 0.0))
        hourly = total / 730 if total else 0.0
        return {"namespace": namespace, "hourly_cost_usd": round(hourly, 4), "monthly_cost_usd": round(total, 2)}

    def workload_monthly_cost(self, namespace: str, workload: str) -> dict:
        payload = self._query("/allocation", {"window": "30d", "aggregate": "namespace,controller"})
        target_key = f"namespace/{namespace}/controller/{workload}"
        alloc = payload.get("data", {}).get(target_key, {})
        total = float(alloc.get("totalCost", 0.0))
        idle = float(alloc.get("idleCost", 0.0))
        return {
            "namespace": namespace,
            "workload": workload,
            "hourly_cost_usd": round(total / 730, 4),
            "monthly_cost_usd": round(total, 2),
            "idle_hourly_waste_usd": round(idle / 730, 4),
            "idle_monthly_waste_usd": round(idle, 2),
        }

    def idle_waste(self, namespace: str | None = None) -> dict:
        payload = self._query("/allocation", {"window": "30d", "aggregate": "namespace"})
        data = payload.get("data", {})
        idle_total = 0.0
        for key, value in data.items():
            if namespace and namespace not in key:
                continue
            idle_total += float(value.get("idleCost", 0.0))
        return {
            "namespace": namespace or "all",
            "idle_hourly_waste_usd": round(idle_total / 730, 4),
            "idle_monthly_waste_usd": round(idle_total, 2),
        }

    def node_hourly_cost(self, node_name: str | None = None) -> dict:
        payload = self._query("/assets", {"window": "1d"})
        assets = payload.get("data", [])
        filtered = [a for a in assets if (not node_name or a.get("name") == node_name)]
        hourly = sum(float(a.get("totalCost", 0.0)) / 24 for a in filtered)
        return {
            "node": node_name or "all",
            "hourly_cost_usd": round(hourly, 4),
            "monthly_cost_usd": round(hourly * 730, 2),
            "assets": filtered,
        }

    def _query(self, path: str, params: dict[str, str]) -> dict:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        with urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))


def _parse_cpu_millicores(value: str) -> int:
    if value.endswith("m"):
        return int(float(value[:-1]))
    if value == "0":
        return 0
    return int(float(value) * 1000)


def _parse_mem_mib(value: str) -> int:
    value = value.strip()
    if value.endswith("Ki"):
        return int(float(value[:-2]) / 1024)
    if value.endswith("Mi"):
        return int(float(value[:-2]))
    if value.endswith("Gi"):
        return int(float(value[:-2]) * 1024)
    if value.endswith("Ti"):
        return int(float(value[:-2]) * 1024 * 1024)
    return int(float(value) / (1024 * 1024)) if value else 0
