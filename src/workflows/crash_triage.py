import uuid
from typing import Any
from langchain_core.messages import HumanMessage
from src.db import enqueue_remediation_proposal, log_audit_event
from src.remediation import Remediation, build_remediation, changes_as_yaml, manifest_path


async def handle_pod_crash_event(
    graph,
    namespace: str,
    pod_name: str,
    deployment_name: str,
    reason: str = "CrashLoopBackOff",
    container: str = "",
    remediation: Remediation | None = None,
    estimated_monthly_savings: float | None = None,
) -> dict[str, Any]:
    thread_id = f"triage-{uuid.uuid4().hex[:8]}"
    incident = {
        "namespace": namespace,
        "pod_name": pod_name,
        "workload": deployment_name,
        "reason": reason,
        "container": container,
    }
    prompt = (
        f"Alert: Pod '{pod_name}' in namespace '{namespace}' (deployment '{deployment_name}') "
        f"entered {reason}. Diagnose the root cause from logs/events and check if this triggered "
        "autoscaler node spend or resource waste."
    )
    result = await graph.ainvoke(
        {
            "messages": [HumanMessage(content=prompt)],
            "thread_id": thread_id,
            "iterations": 0,
            "incident": incident,
        }
    )
    analysis = result["messages"][-1].content

    if remediation is None:
        remediation = _plan(namespace, pod_name, deployment_name, reason, container)
    if estimated_monthly_savings is None:
        estimated_monthly_savings = -remediation.monthly_cost_delta_usd

    proposal = {
        "thread_id": thread_id,
        "namespace": namespace,
        "deployment_name": deployment_name,
        "pod_name": pod_name,
        "reason": reason,
        "remediation": remediation.to_dict(),
        "file_path": manifest_path(namespace, deployment_name),
        "proposed_yaml_patch": changes_as_yaml(remediation.changes) if remediation.changes else "",
        "estimated_monthly_savings": estimated_monthly_savings,
        "analysis": analysis,
    }

    msg_id = enqueue_remediation_proposal(proposal)
    log_audit_event(
        thread_id=thread_id,
        actor="supervisor",
        action_type="proposal_created",
        payload={"pgmq_msg_id": msg_id, **proposal},
    )

    slack_blocks = build_approval_slack_blocks(msg_id=msg_id, proposal=proposal)
    return {
        "thread_id": thread_id,
        "pgmq_msg_id": msg_id,
        "analysis": analysis,
        "proposal": proposal,
        "remediation": remediation,
        "slack_blocks": slack_blocks,
    }


def _plan(namespace: str, pod_name: str, workload: str, reason: str, container: str) -> Remediation:
    from src.providers.factory import get_cluster_provider
    from src.workflows.watcher import CrashIncident

    cluster = get_cluster_provider()
    try:
        logs = cluster.get_pod_logs(namespace, pod_name, 50)
    except Exception:  # logs are only a hint for classification
        logs = ""
    incident = CrashIncident(namespace=namespace, pod_name=pod_name, workload=workload, reason=reason, container=container)
    try:
        return build_remediation(incident, cluster, logs)
    except Exception as exc:
        return Remediation("manual", f"Could not plan an automatic fix ({exc}); investigate manually.")


def build_approval_slack_blocks(msg_id: int, proposal: dict[str, Any], auto_applied: str | None = None) -> list[dict[str, Any]]:
    rem = proposal.get("remediation") or {}
    savings = proposal["estimated_monthly_savings"]
    impact = f"saves `${savings:.2f}/mo`" if savings >= 0 else f"costs `+${-savings:.2f}/mo`"
    proposed = rem.get("summary") or "No automatic fix available."
    patch = proposal.get("proposed_yaml_patch")
    body = (
        f"*Incident:* `{proposal.get('reason', '')}` on `{proposal['namespace']}/{proposal['deployment_name']}`\n"
        f"*Estimated monthly cost impact:* {impact}\n"
        f"*Proposed fix:* {proposed}\n"
        + (f"```{patch}```\n" if patch else "")
        + f"*Diagnosis & Cost Impact:*\n{proposal['analysis'][:1500]}"
    )
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"Havcon Alert: {proposal['namespace']}/{proposal['deployment_name']}",
            },
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": body}},
    ]
    if auto_applied:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": auto_applied}]})
        return blocks

    elements = []
    if rem.get("kind") not in (None, "manual") and rem.get("changes"):
        elements.append(
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Approve & Open Git PR"},
                "style": "primary",
                "action_id": "approve_remediation",
                "value": str(msg_id),
            }
        )
    elements.append(
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Reject" if elements else "Dismiss (manual fix needed)"},
            "style": "danger",
            "action_id": "reject_remediation",
            "value": str(msg_id),
        }
    )
    blocks.append({"type": "actions", "elements": elements})
    return blocks
