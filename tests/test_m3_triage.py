from unittest.mock import patch

from src.config import settings
from src.db import log_audit_event
from src.incident import act
from src.workflows.watcher import CrashIncident, CrashWatcher
from tests.test_mvp_fixes import FakeCluster


def test_m3_incident_enqueues_pgmq_and_builds_slack_buttons(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 1)  # approval flow: queued, not applied
    with (
        patch("src.incident.enqueue_remediation_proposal", return_value=42) as mock_enqueue,
        patch("src.incident.log_audit_event", return_value="uuid-1234") as mock_audit,
    ):
        acted = act(
            CrashIncident("payments-staging", "ledger-worker-99b", "ledger-worker", "OOMKilled", "ledger-worker"),
            FakeCluster(),
        )

    assert acted.msg_id == 42 and acted.path == "approval"
    mock_enqueue.assert_called_once()
    assert [c.args[2] for c in mock_audit.call_args_list] == ["proposal_created"]

    actions_block = next(b for b in acted.slack_blocks if b["type"] == "actions")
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
