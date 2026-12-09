import uuid
from typing import Any
from langchain_core.messages import HumanMessage
from src.db import enqueue_remediation_proposal, log_audit_event


async def handle_pod_crash_event(
    graph,
    namespace: str,
    pod_name: str,
    deployment_name: str,
    reason: str = "CrashLoopBackOff",
    file_path: str = "helm/values.yaml",
    proposed_yaml_patch: str = "resources:\n  requests:\n    cpu: 250m\n    memory: 512Mi",
    estimated_monthly_savings: float = 140.00,
) -> dict[str, Any]:
    thread_id = f"triage-{uuid.uuid4().hex[:8]}"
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
        }
    )
    analysis = result["messages"][-1].content

    proposal = {
        "thread_id": thread_id,
        "namespace": namespace,
        "deployment_name": deployment_name,
        "pod_name": pod_name,
        "file_path": file_path,
        "proposed_yaml_patch": proposed_yaml_patch,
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
        "slack_blocks": slack_blocks,
    }


def build_approval_slack_blocks(msg_id: int, proposal: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"KubeNivarak Alert: {proposal['namespace']}/{proposal['deployment_name']}",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Estimated Monthly Savings:* `${proposal['estimated_monthly_savings']:.2f}/mo`\n"
                    f"*Diagnosis & Cost Impact:*\n{proposal['analysis'][:1500]}"
                ),
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve & Open Git PR"},
                    "style": "primary",
                    "action_id": "approve_remediation",
                    "value": str(msg_id),
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Reject"},
                    "style": "danger",
                    "action_id": "reject_remediation",
                    "value": str(msg_id),
                },
            ],
        },
    ]
