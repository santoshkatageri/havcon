from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContainerStatusRecord:
    name: str
    restart_count: int
    reason: str
    last_terminated_reason: str = ""
    ready: bool = True
    message: str = ""


@dataclass(frozen=True)
class PodRecord:
    namespace: str
    pod_name: str
    workload: str
    phase: str
    reason: str
    container_statuses: list[ContainerStatusRecord]
    age_seconds: int = 0


@dataclass(frozen=True)
class NamespaceEventRecord:
    namespace: str
    type: str
    reason: str
    message: str
    object_name: str = ""


@dataclass(frozen=True)
class DeploymentRecord:
    namespace: str
    name: str
    cpu_request_millicores: int
    memory_request_mib: int
    cpu_limit_millicores: int
    memory_limit_mib: int
    avg_cpu_usage_millicores: int
    avg_memory_usage_mib: int
    replicas: int


@dataclass(frozen=True)
class HPARecord:
    namespace: str
    name: str
    min_replicas: int
    max_replicas: int
    current_replicas: int
    target_cpu_utilization_pct: int


@dataclass(frozen=True)
class NodeRecord:
    name: str
    allocatable_cpu_millicores: int
    allocatable_memory_mib: int
    hourly_cost_usd: float
