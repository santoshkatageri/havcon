"""Slack message for an incident. The message is built from the deterministic plan only; the
model-written report arrives later as a follow-up."""
from typing import Any


def build_approval_slack_blocks(msg_id: int, proposal: dict[str, Any], auto_applied: str | None = None) -> list[dict[str, Any]]:
    rem = proposal.get("remediation") or {}
    savings = proposal["estimated_monthly_savings"]
    impact = f"saves `${savings:.2f}/mo`" if savings > 0 else f"costs `+${-savings:.2f}/mo`" if savings < 0 else "none"
    proposed = rem.get("summary") or "No automatic fix available."
    patch = proposal.get("proposed_yaml_patch")
    body = (
        f"*Incident:* `{proposal.get('reason', '')}` on `{proposal['namespace']}/{proposal['deployment_name']}`\n"
        f"*Estimated monthly cost impact:* {impact}\n"
        f"*Fix:* {proposed}\n"
        + (f"```{patch}```\n" if patch else "")
        + (f"*Cause:* `{rem['cause']}`\n" if rem.get("cause") else "")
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
