"""Did the fix work? Poll the workload until it is healthy or the wait runs out."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from src.diagnosis import pod_reason

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VerifyResult:
    healthy: bool
    seconds: float  # time spent waiting; for a healthy result, the time to healthy


def workload_healthy(cluster, namespace: str, workload: str, generation_before: int) -> bool:
    """Healthy = a new rollout happened (generation moved past the one that was failing), it is
    complete, and no pod of the workload is in a failure state. The generation check stops a
    pod that is momentarily Running between crashes from being mistaken for a fix."""
    generation, complete = cluster.rollout_status(namespace, workload)
    if generation <= generation_before or not complete:
        return False
    pods = [p for p in cluster.list_pods(namespace=namespace) if p.workload == workload]
    return bool(pods) and all(
        not pod_reason(p) and p.phase == "Running" and all(cs.ready for cs in p.container_statuses) for p in pods
    )


def _restarts(cluster, namespace: str, workload: str) -> int:
    return sum(cs.restart_count for p in cluster.list_pods(namespace=namespace) if p.workload == workload for cs in p.container_statuses)


async def wait_healthy(cluster, namespace: str, workload: str, generation_before: int, wait: float, poll: float, stable: float = 0.0) -> VerifyResult:
    """Healthy only once the workload has stayed healthy, with no new container restarts, for
    ``stable`` seconds: a container without a readiness probe is "ready" the moment it starts,
    including one that runs out of memory a few seconds later. The healthy time reported is when
    that stable stretch began."""
    start = time.monotonic()
    since: float | None = None
    baseline = 0
    while True:
        now = time.monotonic()
        try:
            if workload_healthy(cluster, namespace, workload, generation_before):
                restarts = _restarts(cluster, namespace, workload)
                if since is None or restarts > baseline:
                    since, baseline = now, restarts
                if now - since >= stable:
                    return VerifyResult(True, since - start)
            else:
                since = None
        except Exception as exc:  # a failed read is "not yet healthy", not a crash of the whole pass
            since = None
            logger.warning("health check of %s/%s failed: %s", namespace, workload, exc)
        remaining = wait - (time.monotonic() - start)
        if remaining <= 0:
            return VerifyResult(False, time.monotonic() - start)
        await asyncio.sleep(min(poll, remaining))
