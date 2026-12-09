from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from dataclasses import dataclass

from src.agents.supervisor import build_kubenivarak_graph
from src.config import settings
from src.mcp_client import load_cluster_tools
from src.providers.factory import get_cluster_provider
from src.workflows.crash_triage import handle_pod_crash_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CrashIncident:
    namespace: str
    pod_name: str
    workload: str
    reason: str


class CrashWatcher:
    def __init__(self, cooldown_seconds: int | None = None):
        self.cluster_provider = get_cluster_provider()
        self.cooldown_seconds = cooldown_seconds or settings.watcher_cooldown_seconds
        self._seen: dict[tuple[str, str, str], float] = {}

    def scan_once(self) -> list[CrashIncident]:
        incidents: list[CrashIncident] = []
        pods = self.cluster_provider.list_pods(namespace="all")
        for pod in pods:
            reasons = {pod.reason} if pod.reason else set()
            for cs in pod.container_statuses:
                if cs.reason:
                    reasons.add(cs.reason)
            for reason in reasons:
                if reason in {"CrashLoopBackOff", "OOMKilled", "ImagePullBackOff"}:
                    incidents.append(
                        CrashIncident(
                            namespace=pod.namespace,
                            pod_name=pod.pod_name,
                            workload=pod.workload,
                            reason=reason,
                        )
                    )
                    break
        return incidents

    def filter_new_incidents(self, incidents: list[CrashIncident]) -> list[CrashIncident]:
        now = time.time()
        new_incidents: list[CrashIncident] = []
        for incident in incidents:
            key = (incident.namespace, incident.workload, incident.reason)
            last_seen = self._seen.get(key)
            if last_seen and now - last_seen < self.cooldown_seconds:
                continue
            self._seen[key] = now
            new_incidents.append(incident)
        return new_incidents


async def run_watcher_once(graph=None, watcher: CrashWatcher | None = None) -> list[dict]:
    watcher = watcher or CrashWatcher()
    incidents = watcher.filter_new_incidents(watcher.scan_once())
    if not incidents:
        return []

    if graph is None:
        k8s_tools, opencost_tools = await load_cluster_tools()
        graph = build_kubenivarak_graph(k8s_tools=k8s_tools, opencost_tools=opencost_tools)

    outcomes = []
    for incident in incidents:
        outcome = await handle_pod_crash_event(
            graph=graph,
            namespace=incident.namespace,
            pod_name=incident.pod_name,
            deployment_name=incident.workload,
            reason=incident.reason,
            estimated_monthly_savings=138.70,
        )
        outcomes.append({"incident": incident, "outcome": outcome})
    return outcomes


async def _run_cli_once():
    outcomes = await run_watcher_once()
    if not outcomes:
        print("No crash incidents detected.")
        return

    for item in outcomes:
        incident = item["incident"]
        outcome = item["outcome"]
        print(
            f"Detected incident: namespace={incident.namespace} workload={incident.workload} pod={incident.pod_name} reason={incident.reason}"
        )
        print(f"Queued proposal id: {outcome['pgmq_msg_id']}")
        print("Slack blocks:")
        print(json.dumps(outcome["slack_blocks"], indent=2))


def main():
    parser = argparse.ArgumentParser(description="KubeNivarak crash watcher")
    parser.add_argument("--once", action="store_true", help="Run a single detection pass")
    args = parser.parse_args()

    if args.once:
        asyncio.run(_run_cli_once())
    else:
        raise SystemExit("Only --once mode is implemented for MVP")


if __name__ == "__main__":
    main()
