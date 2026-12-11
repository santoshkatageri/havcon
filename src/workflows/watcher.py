from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass

from src import policy
from src.agents.supervisor import build_havcon_graph
from src.autoheal import try_auto_heal
from src.config import settings
from src.db import count_recent_audit
from src.diagnosis import canonical_reason, pick_reason
from src.mcp_client import load_cluster_tools
from src.notify import post_proposal
from src.providers.factory import get_cluster_provider
from src.store import get_store
from src.workflows.crash_triage import build_approval_slack_blocks, handle_pod_crash_event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CrashIncident:
    namespace: str
    pod_name: str
    workload: str
    reason: str
    container: str = ""


READINESS_GRACE_SECONDS = 180


class CrashWatcher:
    def __init__(self, cooldown_seconds: int | None = None):
        self.cluster_provider = get_cluster_provider()
        self.cooldown_seconds = cooldown_seconds or settings.watcher_cooldown_seconds

    def scan_once(self) -> list[CrashIncident]:
        """One incident per workload, with a stable (canonical) reason."""
        incidents: dict[tuple[str, str], CrashIncident] = {}
        watched = policy.watched_namespaces()
        for pod in self.cluster_provider.list_pods(namespace="all"):
            if watched and pod.namespace not in watched:
                continue
            reasons = [cs.reason for cs in pod.container_statuses if cs.reason]
            not_ready = (
                pod.phase == "Running"
                and pod.age_seconds > READINESS_GRACE_SECONDS
                and any(not cs.ready for cs in pod.container_statuses)
            )
            reason = canonical_reason(pick_reason(pod.reason, reasons, ready_failing=not_ready))
            if not reason:
                continue
            container = next((cs.name for cs in pod.container_statuses if cs.reason == reason or not cs.ready), "")
            incidents.setdefault(
                (pod.namespace, pod.workload),
                CrashIncident(namespace=pod.namespace, pod_name=pod.pod_name, workload=pod.workload, reason=reason, container=container),
            )
        return list(incidents.values())

    def filter_new_incidents(self, incidents: list[CrashIncident]) -> list[CrashIncident]:
        """Drop incidents whose workload already has a proposal inside the cooldown.

        The key is namespace+workload, not the reason: a crash loop flips between
        OOMKilled, CrashLoopBackOff and Error while it is one incident.

        The memory lives in the store (Postgres in-cluster), not in this process, so a
        CronJob that starts a fresh process every run does not re-propose.
        """
        return [
            i
            for i in incidents
            if count_recent_audit("proposal_created", i.namespace, i.workload, self.cooldown_seconds) == 0
        ]


async def run_watcher_once(graph=None, watcher: CrashWatcher | None = None) -> list[dict]:
    watcher = watcher or CrashWatcher()
    incidents = watcher.filter_new_incidents(watcher.scan_once())
    if not incidents:
        return []

    if graph is None:
        k8s_tools, opencost_tools = await load_cluster_tools()
        graph = build_havcon_graph(k8s_tools=k8s_tools, opencost_tools=opencost_tools)

    outcomes = []
    for incident in incidents:
        outcome = await handle_pod_crash_event(
            graph=graph,
            namespace=incident.namespace,
            pod_name=incident.pod_name,
            deployment_name=incident.workload,
            reason=incident.reason,
            container=incident.container,
        )
        applied, note = try_auto_heal(outcome["proposal"], outcome["pgmq_msg_id"], watcher.cluster_provider)
        if applied:
            outcome["slack_blocks"] = build_approval_slack_blocks(outcome["pgmq_msg_id"], outcome["proposal"], auto_applied=note)
        outcome["auto_healed"] = applied
        outcome["policy_note"] = note
        post_proposal(
            outcome["slack_blocks"],
            f"Havcon: {incident.reason} on {incident.namespace}/{incident.workload}" + (" (auto-healed)" if applied else ""),
        )
        outcomes.append({"incident": incident, "outcome": outcome})
    return outcomes


async def _run_cli_once():
    policy.announce_mode(get_store())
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
        print(f"Remediation: {outcome['remediation'].summary}")
        print(f"Auto-healed: {outcome['auto_healed']} ({outcome['policy_note']})")


def main():
    parser = argparse.ArgumentParser(description="Havcon crash watcher")
    parser.add_argument("--once", action="store_true", help="Run a single detection pass")
    args = parser.parse_args()

    if args.once:
        asyncio.run(_run_cli_once())
    else:
        raise SystemExit("Only --once mode is implemented for MVP")


if __name__ == "__main__":
    main()
