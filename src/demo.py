from __future__ import annotations

import asyncio
from unittest.mock import patch

from src.api.slack_webhook import process_slack_action_payload
from src.store import MemoryStore, get_store, reset_store_for_tests
from src.workflows.watcher import run_watcher_once


async def _run_demo():
    reset_store_for_tests(MemoryStore())

    outcomes = await run_watcher_once()
    if not outcomes:
        print("No incident detected in simulated cluster.")
        return

    first = outcomes[0]
    incident = first["incident"]
    triage = first["outcome"]

    print("=== Havcon Offline Demo ===")
    print(f"Detected incident: {incident.namespace}/{incident.workload} pod={incident.pod_name} reason={incident.reason}")
    print(f"Plan: {triage['remediation'].summary}")
    print(f"Report: {triage['report']}")
    print(f"Monthly cost impact: {triage['remediation'].monthly_cost_delta_usd:+.2f} USD (positive = costs more)")
    print(f"Queued proposal id: {triage['pgmq_msg_id']}")

    mock_pr_url = "https://github.com/example/k8s-gitops/pull/101"
    with patch("src.api.slack_webhook.create_gitops_remediation_pr", return_value=mock_pr_url):
        action_result = process_slack_action_payload(
            {
                "user": {"id": "UDEMO"},
                "actions": [{"action_id": "approve_remediation", "value": str(triage["pgmq_msg_id"])}],
            },
            pr_creator=lambda proposal, approved_by: mock_pr_url,
        )

    print(f"Approval result: {action_result['text']}")
    print(f"PR URL: {mock_pr_url}")

    events = get_store().list_audit_events()
    print("Audit trail:")
    for evt in events:
        print(f"- {evt['action_type']} ({evt['actor']})")


if __name__ == "__main__":
    asyncio.run(_run_demo())
