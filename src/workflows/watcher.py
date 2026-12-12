from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass

from src import policy
from src.config import settings
from src.db import count_recent_audit
from src.diagnosis import pod_reason
from src.incident import act, conclude
from src.notify import post_followup, post_proposal
from src.providers.factory import get_cluster_provider
from src.store import get_store

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CrashIncident:
    namespace: str
    pod_name: str
    workload: str
    reason: str
    container: str = ""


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
            reason = pod_reason(pod)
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


async def run_watcher_once(watcher: CrashWatcher | None = None, llm=None) -> list[dict]:
    """Detect, decide and act on every new incident, then verify and report.

    No model is called until each fix has been decided, applied (or queued for approval) and
    announced. The verify waits of all applied fixes run concurrently.
    """
    watcher = watcher or CrashWatcher()
    incidents = watcher.filter_new_incidents(watcher.scan_once())
    if not incidents:
        return []

    cluster = watcher.cluster_provider
    acted = []
    for incident in incidents:
        a = act(incident, cluster)
        applied = a.heal.applied
        ts = post_proposal(
            a.slack_blocks,
            f"Havcon: {incident.reason} on {incident.namespace}/{incident.workload}" + (" (auto-healed)" if applied else ""),
        )
        acted.append((a, ts))

    concluded = await asyncio.gather(*(conclude(a, cluster, llm) for a, _ in acted))
    outcomes = []
    for (a, ts), result in zip(acted, concluded):
        post_followup(f"Havcon report for {a.incident.namespace}/{a.incident.workload}: {result['report']}", ts)
        outcomes.append(
            {
                "incident": a.incident,
                "outcome": {
                    "thread_id": a.thread_id,
                    "pgmq_msg_id": a.msg_id,
                    "proposal": a.proposal,
                    "remediation": a.remediation,
                    "slack_blocks": a.slack_blocks,
                    "auto_healed": a.heal.applied,
                    "policy_note": a.heal.note,
                    **result,
                },
            }
        )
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
        print(f"Verify: {outcome['outcome']['verify']}")
        print(f"Report: {outcome['report']}")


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
