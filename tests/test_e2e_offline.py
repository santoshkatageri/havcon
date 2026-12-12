from unittest.mock import patch

import pytest

from src.api.slack_webhook import process_slack_action_payload
from src.store import MemoryStore, get_store, reset_store_for_tests
from src.workflows.watcher import run_watcher_once


@pytest.mark.asyncio
async def test_end_to_end_watcher_to_approval_to_pr_and_audit_trail():
    reset_store_for_tests(MemoryStore())

    outcomes = await run_watcher_once()
    assert outcomes, "Expected at least one simulated crash incident"

    msg_id = outcomes[0]["outcome"]["pgmq_msg_id"]

    with patch("src.api.slack_webhook.create_gitops_remediation_pr", return_value="https://github.com/org/repo/pull/12"):
        action_response = process_slack_action_payload(
            {
                "user": {"id": "UAPPROVER"},
                "actions": [{"action_id": "approve_remediation", "value": str(msg_id)}],
            },
            pr_creator=lambda proposal, approved_by: "https://github.com/org/repo/pull/12",
        )

    assert "https://github.com/org/repo/pull/12" in action_response["text"]

    events = get_store().list_audit_events()
    actions = [e["action_type"] for e in events]
    assert "proposal_created" in actions
    assert "approved" in actions
    assert "pr_opened" in actions
