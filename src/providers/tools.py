from __future__ import annotations

from dataclasses import asdict

from langchain_core.tools import tool

from src.providers.factory import get_cluster_provider, get_cost_provider
from src.scope import filter_namespaced, namespace_allowed, refusal


cluster_provider = get_cluster_provider()
cost_provider = get_cost_provider(cluster_provider)


@tool
def cluster_list_pods(namespace: str = "all") -> list[dict]:
    """List pods with container restart counts and reasons for the given namespace (or 'all')."""
    if namespace in ("", "all", "*"):
        return filter_namespaced([asdict(p) for p in cluster_provider.list_pods("all")])
    if not namespace_allowed(namespace):
        return [{"error": refusal(namespace)}]
    return [asdict(p) for p in cluster_provider.list_pods(namespace)]


@tool
def cluster_get_pod_logs(namespace: str, pod_name: str, tail_lines: int = 50) -> str:
    """Return recent pod logs for root-cause analysis."""
    if not namespace_allowed(namespace):
        return refusal(namespace)
    return cluster_provider.get_pod_logs(namespace, pod_name, tail_lines)


@tool
def cluster_list_namespace_events(namespace: str) -> list[dict]:
    """List Kubernetes events in a namespace including warning reasons like OOMKilled or BackOff."""
    if not namespace_allowed(namespace):
        return [{"error": refusal(namespace)}]
    return [asdict(e) for e in cluster_provider.list_namespace_events(namespace)]


@tool
def cluster_list_deployments(namespace: str = "all") -> list[dict]:
    """List deployments with resource requests/limits and observed usage."""
    if namespace in ("", "all", "*"):
        return filter_namespaced([asdict(d) for d in cluster_provider.list_deployments("all")])
    if not namespace_allowed(namespace):
        return [{"error": refusal(namespace)}]
    return [asdict(d) for d in cluster_provider.list_deployments(namespace)]


@tool
def cluster_list_hpas(namespace: str = "all") -> list[dict]:
    """List HorizontalPodAutoscaler policies and current replica state."""
    if namespace in ("", "all", "*"):
        return filter_namespaced([asdict(h) for h in cluster_provider.list_hpas("all")])
    if not namespace_allowed(namespace):
        return [{"error": refusal(namespace)}]
    return [asdict(h) for h in cluster_provider.list_hpas(namespace)]


@tool
def cluster_list_nodes() -> list[dict]:
    """List nodes with allocatable capacity and hourly node cost estimates."""
    return [asdict(n) for n in cluster_provider.list_nodes()]


@tool
def cost_namespace_allocation_spend(namespace: str) -> dict:
    """Get namespace USD spend with hourly and monthly totals and idle waste."""
    if not namespace_allowed(namespace):
        return {"error": refusal(namespace)}
    return cost_provider.namespace_allocation_spend(namespace)


@tool
def cost_workload_monthly_cost(namespace: str, workload: str) -> dict:
    """Get monthly and hourly workload costs including idle waste for a workload."""
    if not namespace_allowed(namespace):
        return {"error": refusal(namespace)}
    return cost_provider.workload_monthly_cost(namespace, workload)


@tool
def cost_idle_waste(namespace: str = "all") -> dict:
    """Calculate idle CPU/memory waste in USD for a namespace or all namespaces."""
    if not namespace_allowed(namespace):
        return {"error": refusal(namespace)}
    return cost_provider.idle_waste(namespace)


@tool
def cost_node_hourly_cost(node_name: str = "") -> dict:
    """Get node hourly and monthly cost in USD, optionally filtered to one node."""
    return cost_provider.node_hourly_cost(node_name or None)


def get_local_provider_tools() -> tuple[list, list]:
    return (
        [
            cluster_list_pods,
            cluster_get_pod_logs,
            cluster_list_namespace_events,
            cluster_list_deployments,
            cluster_list_hpas,
            cluster_list_nodes,
        ],
        [
            cost_namespace_allocation_spend,
            cost_workload_monthly_cost,
            cost_idle_waste,
            cost_node_hourly_cost,
        ],
    )
