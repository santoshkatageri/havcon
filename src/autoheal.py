"""Non-production auto-heal: apply a planned fix without waiting for a human.

Gated by src/policy.py (off whenever HAVCON_PROD is set, never in protected
namespaces) and rate-limited per workload. Every action is audited, and a
failure releases nothing it did not take: the proposal stays in the queue.
"""
from __future__ import annotations

import logging

from src import policy
from src.config import settings
from src.db import archive_proposal, claim_proposal, count_recent_audit, log_audit_event, release_proposal

logger = logging.getLogger(__name__)

HOUR = 3600


def try_auto_heal(proposal: dict, msg_id: int, cluster) -> tuple[bool, str]:
    """Return (applied, note). ``note`` explains the outcome for Slack/audit."""
    ns, workload, thread_id = proposal["namespace"], proposal["deployment_name"], proposal["thread_id"]
    rem = proposal.get("remediation") or {}

    allowed, why = policy.auto_apply_allowed(ns)
    if not allowed:
        return False, why
    if rem.get("kind") in (None, "manual") or not rem.get("changes"):
        return False, "no automatic fix available"

    recent = count_recent_audit("auto_applied", ns, workload, HOUR)
    if recent >= settings.havcon_autoheal_max_per_hour:
        log_audit_event(thread_id, "havcon", "auto_apply_skipped", {"namespace": ns, "deployment_name": workload, "reason": proposal.get("reason"), "why": "rate limit"})
        return False, f"auto-heal rate limit reached ({recent}/{settings.havcon_autoheal_max_per_hour} per hour); needs approval"

    if claim_proposal(msg_id) is None:
        return False, "proposal already taken"
    try:
        cluster.apply_container_patch(ns, workload, rem["container"], rem["changes"])
    except Exception as exc:
        release_proposal(msg_id)
        log_audit_event(thread_id, "havcon", "auto_apply_failed", {"namespace": ns, "deployment_name": workload, "reason": proposal.get("reason"), "error": str(exc)})
        logger.exception("auto-heal failed for %s/%s", ns, workload)
        return False, f"auto-heal failed: {exc}"

    archive_proposal(msg_id)
    log_audit_event(
        thread_id,
        "havcon",
        "auto_applied",
        {"pgmq_msg_id": msg_id, "namespace": ns, "deployment_name": workload, "reason": proposal.get("reason"), "remediation": rem, "policy": why},
    )
    return True, f"Auto-applied (no approval needed, {why}): {rem.get('summary')}"
