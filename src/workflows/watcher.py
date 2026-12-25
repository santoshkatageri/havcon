from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass

from src import policy
from src.config import settings
from src.db import count_recent_audit
from src.diagnosis import canonical_reason, pick_reason
from src.incident import propose, record, report
from src.notify import post_proposal
from src.providers.factory import get_cluster_provider

logger = logging.getLogger(__name__)

# A running pod must stay unready this long before it counts as ReadinessProbeFailing.
READINESS_GRACE_SECONDS = 180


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
            # Protected namespaces stay out even when explicitly listed as watched.
            if policy.is_protected_namespace(pod.namespace):
                continue
            if watched and pod.namespace not in watched:
                continue
            statuses = pod.container_statuses
            ready_failing = (
                pod.phase == "Running"
                and pod.age_seconds > READINESS_GRACE_SECONDS
                and any(not cs.ready for cs in statuses)
            )
            # Classify only the current state: last_terminated_reason is history, and a
            # recovered (Running, ready) pod with a past OOMKilled is not an incident.
            raw = pick_reason(
                pod.reason,
                [cs.reason for cs in statuses if cs.reason],
                ready_failing,
            )
            if not raw:
                continue
            reason = canonical_reason(raw)
            container = next(
                (cs.name for cs in statuses if cs.reason == raw),
                next((cs.name for cs in statuses if not cs.ready), ""),
            )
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


async def run_watcher_once(graph=None, watcher: CrashWatcher | None = None, llm=None) -> list[dict]:
    """Detect, plan and queue a proposal for every new incident, record it, then report.

    Nothing is applied: each fix goes to the human approval flow, which opens a GitOps PR.
    ``graph`` is accepted for compatibility and not called; planning needs no model. The only
    model use is one tool-free report per incident, after its proposal and record exist.
    """
    del graph  # legacy argument: the supervisor graph is not on the incident path
    watcher = watcher or CrashWatcher()
    incidents = watcher.filter_new_incidents(watcher.scan_once())
    if not incidents:
        return []

    cluster = watcher.cluster_provider
    outcomes = []
    for incident in incidents:
        p = propose(incident, cluster)
        status = "awaiting approval" if p.path == "approval" else "manual investigation required"
        try:
            post_proposal(p.slack_blocks, f"Havcon: {incident.reason} on {incident.namespace}/{incident.workload} ({status})")
        except Exception as exc:  # noqa: BLE001 - Slack is best-effort; the proposal is already queued and audited
            logger.warning("posting proposal #%s failed (%s)", p.msg_id, type(exc).__name__)
        recorded = record(p)
        outcomes.append((p, recorded))

    reports = await asyncio.gather(*(report(p, o, cluster, llm) for p, o in outcomes))
    return [
        {
            "incident": p.incident,
            "outcome": {
                "thread_id": p.thread_id,
                "pgmq_msg_id": p.msg_id,
                "analysis": p.analysis,
                "proposal": p.proposal,
                "remediation": p.remediation,
                "slack_blocks": p.slack_blocks,
                "auto_healed": False,
                "policy_note": (
                    "queued for human approval and GitOps PR" if p.path == "approval" else "manual investigation required"
                ),
                "outcome": o,
                "report": r,
            },
        }
        for (p, o), r in zip(outcomes, reports)
    ]


async def _run_cli_once():
    # No approval-mode announcement: this watcher only queues proposals and never auto-applies.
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
        print(f"Status: {outcome['policy_note']}")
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
