from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage

from src.db import log_audit_event
from src.workflows.crash_triage import handle_pod_crash_event
from src.workflows.watcher import CrashWatcher


@pytest.mark.asyncio
async def test_m3_crash_triage_enqueues_pgmq_and_builds_slack_buttons():
    fake_graph = MagicMock()
    fake_graph.ainvoke = AsyncMock(
        return_value={
            "messages": [
                AIMessage(
                    content="Pod OOMKilled at 512Mi limit; triggered node scale-up costing $0.19/hr ($138.70/mo)."
                )
            ]
        }
    )

    with (
        patch("src.workflows.crash_triage.enqueue_remediation_proposal", return_value=42) as mock_enqueue,
        patch("src.workflows.crash_triage.log_audit_event", return_value="uuid-1234") as mock_audit,
    ):
        outcome = await handle_pod_crash_event(
            graph=fake_graph,
            namespace="payments-staging",
            pod_name="ledger-worker-99b",
            deployment_name="ledger-worker",
            reason="OOMKilled",
            estimated_monthly_savings=138.70,
        )

    assert outcome["pgmq_msg_id"] == 42
    mock_enqueue.assert_called_once()
    mock_audit.assert_called_once()

    actions_block = next(b for b in outcome["slack_blocks"] if b["type"] == "actions")
    button_ids = [el["action_id"] for el in actions_block["elements"]]
    assert button_ids == ["approve_remediation", "reject_remediation"]


def test_m3_watcher_deduplicates_by_namespace_workload_reason_within_cooldown():
    watcher = CrashWatcher(cooldown_seconds=3600)
    incidents = watcher.scan_once()
    first_batch = watcher.filter_new_incidents(incidents)
    for i in first_batch:  # a proposal for each incident is what the store remembers
        log_audit_event("t", "supervisor", "proposal_created", {"namespace": i.namespace, "deployment_name": i.workload, "reason": i.reason})
    second_batch = watcher.filter_new_incidents(incidents)

    assert len(first_batch) >= 1
    assert second_batch == []
