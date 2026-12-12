"""Non-production auto-heal: apply a planned fix without waiting for a human.

Gated by src/policy.py (off whenever HAVCON_PROD is set, never in protected
namespaces) and rate-limited per workload. Every action is audited, and a
failure releases nothing it did not take: the proposal stays in the queue.
"""
from __future__ import annotations

import logging
from typing import NamedTuple

from src import policy
from src.api.github_pr import push_remediation
from src.config import settings
from src.db import archive_proposal, claim_proposal, count_recent_audit, log_audit_event, release_proposal
from src.redact import redact_changes
from src.remediation import inverse_changes

logger = logging.getLogger(__name__)

HOUR = 3600


class HealResult(NamedTuple):
    applied: bool
    note: str  # explains the outcome for Slack/audit
    via: str = ""  # "patch" (direct API patch) or "git" (commit pushed; Argo CD syncs)
    revert: dict | None = None  # change set that undoes a direct patch; None for git


def try_auto_heal(proposal: dict, msg_id: int, cluster) -> HealResult:
    ns, workload, thread_id = proposal["namespace"], proposal["deployment_name"], proposal["thread_id"]
    rem = proposal.get("remediation") or {}

    allowed, why = policy.auto_apply_allowed(ns)
    if not allowed:
        return HealResult(False, why)
    if rem.get("kind") in (None, "manual") or not rem.get("changes"):
        return HealResult(False, "no automatic fix available")

    recent = count_recent_audit("auto_applied", ns, workload, HOUR)
    if recent >= settings.havcon_autoheal_max_per_hour:
        log_audit_event(thread_id, "havcon", "auto_apply_skipped", {"namespace": ns, "deployment_name": workload, "reason": proposal.get("reason"), "why": "rate limit"})
        return HealResult(False, f"auto-heal rate limit reached ({recent}/{settings.havcon_autoheal_max_per_hour} per hour); needs approval")

    # An Argo CD-managed workload is fixed through git: a direct patch would be reverted
    # by Argo's self-heal. Without a GitOps checkout to push to, a human approves a PR.
    app = cluster.argo_app(ns, workload)
    if app and not settings.havcon_gitops_push:
        return HealResult(False, f"managed by Argo CD app '{app}': a direct patch would be reverted; approve to open a PR")

    if claim_proposal(msg_id) is None:
        return HealResult(False, "proposal already taken")
    via_kind, revert = ("git", None) if app else ("patch", None)
    try:
        if app:
            via = f"git commit {push_remediation(proposal)} (Argo CD app '{app}' will sync)"
        else:
            via = "direct API patch"
            before = next((c for c in cluster.get_deployment_containers(ns, workload) or [] if c["name"] == rem["container"]), None)
            if before is None:
                raise ValueError(f"container {rem['container']} not found in {ns}/{workload}")
            revert = inverse_changes(before, rem["changes"])
            cluster.apply_container_patch(ns, workload, rem["container"], rem["changes"])
    except Exception as exc:
        release_proposal(msg_id)
        log_audit_event(thread_id, "havcon", "auto_apply_failed", {"namespace": ns, "deployment_name": workload, "reason": proposal.get("reason"), "error": str(exc)})
        logger.exception("auto-heal failed for %s/%s", ns, workload)
        return HealResult(False, f"auto-heal failed: {exc}")

    archive_proposal(msg_id)
    log_audit_event(
        thread_id,
        "havcon",
        "auto_applied",
        {"pgmq_msg_id": msg_id, "namespace": ns, "deployment_name": workload, "reason": proposal.get("reason"), "remediation": {**rem, "changes": redact_changes(rem["changes"])}, "policy": why, "via": via},
    )
    return HealResult(True, f"Auto-applied via {via} ({why}): {rem.get('summary')}", via_kind, revert)
