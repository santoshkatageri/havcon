"""The incident path: detect -> plan -> propose -> record -> explain.

Planning is deterministic code and runs without a model. The fix is never applied here: it is
queued for the existing human approval flow, which opens a GitOps PR (src/api/github_pr.py).
Until GitOps reconciles an approved change, the outcome is recorded as pending verification.
The single tool-free report (src/report.py) runs last, after the record, and only produces text.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from src.db import enqueue_remediation_proposal, log_audit_event
from src.redact import redact_changes, redact_text
from src.remediation import (
    Remediation,
    build_remediation,
    changes_as_yaml,
    manifest_path,
)
from src.workflows.crash_triage import build_approval_slack_blocks

logger = logging.getLogger(__name__)

PENDING = "pending_gitops_reconciliation"
# Version of the deterministic planner recorded on each incident outcome; bump when plan rules change.
REMEDIATOR_VERSION = "1"


@dataclass
class Proposed:
    """What the plan/propose phase did for one incident. Nothing was written to the cluster."""

    incident: Any  # CrashIncident
    thread_id: str
    msg_id: int
    proposal: dict[str, Any]
    remediation: Remediation
    path: str  # approval | manual
    analysis: str
    slack_blocks: list[dict[str, Any]]


def plan(incident, cluster) -> Remediation:
    """Deterministic plan from read-only cluster state. No model is involved."""
    try:
        logs = cluster.get_pod_logs(incident.namespace, incident.pod_name, 50)
    except Exception:  # noqa: BLE001 - logs are an optional hint; any provider failure falls back to no logs
        logs = ""
    try:
        return build_remediation(incident, cluster, logs)
    except Exception as exc:  # noqa: BLE001 - an unplannable incident becomes a manual proposal, not a crash
        return Remediation("manual", f"Could not plan an automatic fix ({type(exc).__name__}); investigate manually.")


def _analysis(incident, rem: Remediation, path: str) -> str:
    action = (
        "Queued for human approval; approving opens a GitOps PR. Nothing was applied to the cluster."
        if path == "approval"
        else "No safe automatic change is known; a human must investigate. Nothing was applied."
    )
    return redact_text(f"{incident.reason} on {incident.namespace}/{incident.workload}. Cause: {rem.cause or 'unknown'}. Plan: {rem.summary} {action}")


def propose(incident, cluster) -> Proposed:
    """Plan and queue a proposal for approval, then audit it. Never writes to the cluster or Git."""
    thread_id = f"triage-{uuid.uuid4().hex[:8]}"
    rem = plan(incident, cluster)
    path = "approval" if rem.actionable else "manual"
    analysis = _analysis(incident, rem, path)
    proposal = {
        "thread_id": thread_id,
        "namespace": incident.namespace,
        "deployment_name": incident.workload,
        "pod_name": incident.pod_name,
        "reason": incident.reason,
        "remediation": rem.to_dict(),
        "file_path": manifest_path(incident.namespace, incident.workload),
        "proposed_yaml_patch": changes_as_yaml(redact_changes(rem.changes)) if rem.changes else "",
        "estimated_monthly_savings": -rem.monthly_cost_delta_usd or 0.0,
        "analysis": analysis,
    }
    # The queued proposal keeps the real change set the approved GitOps PR must write.
    msg_id = enqueue_remediation_proposal(proposal)
    audited = {**proposal, "remediation": {**proposal["remediation"], "changes": redact_changes(rem.changes)}}
    log_audit_event(thread_id, "havcon", "proposal_created", {"pgmq_msg_id": msg_id, **audited})
    blocks = build_approval_slack_blocks(msg_id, proposal)
    return Proposed(incident, thread_id, msg_id, proposal, rem, path, analysis, blocks)


def record(p: Proposed) -> dict[str, Any]:
    """Write the outcome record. No rollout is claimed: GitOps has not reconciled anything yet."""
    outcome = {
        "pgmq_msg_id": p.msg_id,
        "namespace": p.incident.namespace,
        "deployment_name": p.incident.workload,
        "reason": p.incident.reason,
        "remediator": p.remediation.kind,
        "remediator_version": REMEDIATOR_VERSION,
        "plan": {**p.remediation.to_dict(), "changes": redact_changes(p.remediation.changes)},
        "path": p.path,
        "verify": PENDING if p.path == "approval" else "not_applicable",
        # Approve/Reject/PR are audited separately (approved / rejected / pr_opened, same thread_id).
        "human_action": "pending",
    }
    log_audit_event(p.thread_id, "havcon", "incident_outcome", outcome)
    return outcome


async def report(p: Proposed, outcome: dict[str, Any], cluster, llm=None) -> str:
    """At most one tool-free report, after the record. A failure never affects the proposal."""
    from src.report import explain

    try:
        return await explain(p.incident, p.remediation, {k: outcome[k] for k in ("path", "verify")}, llm)
    except Exception as exc:  # noqa: BLE001 - the report is optional; the proposal is already queued and recorded
        logger.warning("incident report failed (%s); using the deterministic analysis", type(exc).__name__)
        return p.analysis
