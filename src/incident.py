"""The incident path: detect -> decide -> act -> verify -> record -> explain.

Everything up to and including the outcome record is deterministic code and runs without a
model. The single LLM call (src/report.py) comes last and only produces text. The model's
output is never an input to planning, policy or the cluster.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from src.autoheal import HealResult, try_auto_heal
from src.config import settings
from src.db import enqueue_remediation_proposal, log_audit_event
from src.redact import redact_changes
from src.remediation import REMEDIATOR_VERSION, Remediation, build_remediation, changes_as_yaml, manifest_path
from src.report import explain
from src.verify import wait_healthy
from src.workflows.crash_triage import build_approval_slack_blocks

logger = logging.getLogger(__name__)


@dataclass
class Acted:
    """What the decide/act phase did for one incident."""

    incident: Any  # CrashIncident
    thread_id: str
    msg_id: int
    proposal: dict[str, Any]
    remediation: Remediation
    heal: HealResult
    path: str  # auto | gitops | approval | manual
    generation_before: int
    slack_blocks: list[dict[str, Any]]


def plan(incident, cluster) -> Remediation:
    try:
        logs = cluster.get_pod_logs(incident.namespace, incident.pod_name, 50)
    except Exception:  # logs are only a hint for classification
        logs = ""
    try:
        return build_remediation(incident, cluster, logs)
    except Exception as exc:
        return Remediation("manual", f"Could not plan an automatic fix ({exc}); investigate manually.")


def act(incident, cluster) -> Acted:
    """Decide (deterministic plan + policy) and act. No model is involved."""
    thread_id = f"triage-{uuid.uuid4().hex[:8]}"
    rem = plan(incident, cluster)
    proposal = {
        "thread_id": thread_id,
        "namespace": incident.namespace,
        "deployment_name": incident.workload,
        "pod_name": incident.pod_name,
        "reason": incident.reason,
        "remediation": rem.to_dict(),
        "file_path": manifest_path(incident.namespace, incident.workload),
        "proposed_yaml_patch": changes_as_yaml(redact_changes(rem.changes)) if rem.changes else "",
        "estimated_monthly_savings": -rem.monthly_cost_delta_usd,
    }
    msg_id = enqueue_remediation_proposal(proposal)
    # The audit copy is redacted; the queued proposal keeps the real change set it must apply.
    audited = {**proposal, "remediation": {**proposal["remediation"], "changes": redact_changes(rem.changes)}}
    log_audit_event(thread_id, "havcon", "proposal_created", {"pgmq_msg_id": msg_id, **audited})

    try:
        generation_before = cluster.rollout_status(incident.namespace, incident.workload)[0]
    except Exception:
        generation_before = 0
    heal = try_auto_heal(proposal, msg_id, cluster)
    path = ("gitops" if heal.via == "git" else "auto") if heal.applied else ("approval" if rem.actionable else "manual")
    blocks = build_approval_slack_blocks(msg_id, proposal, auto_applied=heal.note if heal.applied else None)
    return Acted(incident, thread_id, msg_id, proposal, rem, heal, path, generation_before, blocks)


async def conclude(a: Acted, cluster, llm=None) -> dict[str, Any]:
    """Verify an applied fix (reverting it if unhealthy), write the outcome record, then explain."""
    ns, workload = a.incident.namespace, a.incident.workload
    verify, time_to_healthy = "not_applicable", None
    if a.heal.applied:
        wait = settings.havcon_verify_wait_seconds
        if wait <= 0:
            verify = "not_verified"
        else:
            result = await wait_healthy(cluster, ns, workload, a.generation_before, wait, settings.havcon_verify_poll_seconds, settings.havcon_verify_stable_seconds)
            if result.healthy:
                verify, time_to_healthy = "healthy", round(result.seconds, 1)
            elif a.heal.revert is None:
                verify = "unhealthy_not_reverted"  # GitOps change: a human reverts the commit
            else:
                verify = _revert(a, cluster)

    outcome = {
        "namespace": ns,
        "deployment_name": workload,
        "reason": a.incident.reason,
        "remediator": a.remediation.kind,
        "remediator_version": REMEDIATOR_VERSION,
        "plan": {**a.remediation.to_dict(), "changes": redact_changes(a.remediation.changes)},
        "path": a.path,
        "verify": verify,
        "time_to_healthy_seconds": time_to_healthy,  # from the apply to the first healthy check
        # Approve/Reject are audited separately (approved / rejected rows, same thread_id).
        "human_action": "pending" if a.path == "approval" else None,
    }
    log_audit_event(a.thread_id, "havcon", "incident_outcome", outcome)
    report = await explain(cluster, a.incident, a.remediation, {k: outcome[k] for k in ("path", "verify", "time_to_healthy_seconds")}, llm)
    return {"outcome": outcome, "report": report}


def _revert(a: Acted, cluster) -> str:
    ns, workload, rem = a.incident.namespace, a.incident.workload, a.remediation
    try:
        cluster.apply_container_patch(ns, workload, rem.container, a.heal.revert)
    except Exception as exc:
        logger.exception("revert of %s/%s failed", ns, workload)
        log_audit_event(a.thread_id, "havcon", "revert_failed", {"namespace": ns, "deployment_name": workload, "reason": a.incident.reason, "error": str(exc)})
        return "unhealthy_revert_failed"
    log_audit_event(a.thread_id, "havcon", "reverted", {"namespace": ns, "deployment_name": workload, "reason": a.incident.reason, "waited_seconds": settings.havcon_verify_wait_seconds})
    return "unhealthy_reverted"
