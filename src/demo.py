from __future__ import annotations

import asyncio
import re
from unittest.mock import patch

from src.agents.supervisor import build_kubenivarak_graph
from src.api.slack_webhook import process_slack_action_payload
from src.mcp_client import load_cluster_tools
from src.store import MemoryStore, get_store, reset_store_for_tests
from src.workflows.watcher import run_watcher_once


async def _run_demo():
    reset_store_for_tests(MemoryStore())

    k8s_tools, opencost_tools = await load_cluster_tools()
    graph = build_kubenivarak_graph(k8s_tools=k8s_tools, opencost_tools=opencost_tools)

    outcomes = await run_watcher_once(graph=graph)
    if not outcomes:
        print("No incident detected in simulated cluster.")
        return

    first = outcomes[0]
    incident = first["incident"]
    triage = first["outcome"]

    print("=== KubeNivarak Offline Demo ===")
    print(f"Detected incident: {incident.namespace}/{incident.workload} pod={incident.pod_name} reason={incident.reason}")
    print(f"Root cause summary: {triage['analysis']}")

    dollars = re.findall(r"\$\d+(?:\.\d+)?", triage["analysis"])
    hourly = dollars[0] if dollars else "$0.00"
    monthly = dollars[1] if len(dollars) > 1 else "$0.00"
    print(f"Hourly cost impact: {hourly}/hr")
    print(f"Monthly cost impact: {monthly}/mo")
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
