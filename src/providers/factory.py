from __future__ import annotations

import logging

from src.config import settings
from src.providers.interfaces import ClusterProvider, CostProvider
from src.providers.real import KubernetesClusterProvider, OpenCostProvider
from src.providers.simulated import SimulatedClusterProvider, SimulatedCostProvider

logger = logging.getLogger(__name__)


def get_cluster_provider() -> ClusterProvider:
    provider_mode = settings.kubenivarak_cluster.lower().strip()
    if provider_mode == "kubernetes":
        try:
            return KubernetesClusterProvider()
        except Exception as exc:
            logger.warning("Kubernetes provider unavailable, falling back to simulated: %s", exc)
    return SimulatedClusterProvider()


def get_cost_provider(cluster_provider: ClusterProvider | None = None) -> CostProvider:
    provider_mode = settings.kubenivarak_cost.lower().strip()
    if provider_mode == "opencost":
        try:
            return OpenCostProvider()
        except Exception as exc:
            logger.warning("OpenCost provider unavailable, falling back to simulated: %s", exc)
    return SimulatedCostProvider(cluster=cluster_provider)
