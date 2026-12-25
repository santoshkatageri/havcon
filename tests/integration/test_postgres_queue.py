import asyncio
import json
import os
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import psycopg
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from src.api.slack_webhook import app
from src.config import settings
from src.db import enqueue_remediation_proposal, log_audit_event, read_and_archive_proposal
from src.store import PostgresStore, reset_store_for_tests
from src.workflows.crash_triage import handle_pod_crash_event

pytestmark = pytest.mark.integration


def _test_db_url() -> str:
    db_url = os.getenv("HAVCON_TEST_DATABASE_URL", "").strip()
    if not db_url:
        pytest.skip("integration skipped: HAVCON_TEST_DATABASE_URL is not set")
    return db_url


@pytest.fixture
def pg_conn():
    db_url = _test_db_url()
    try:
        with psycopg.connect(db_url, connect_timeout=3) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
            yield conn
    except psycopg.Error as exc:
        pytest.skip(f"integration skipped: cannot connect to HAVCON_TEST_DATABASE_URL ({exc})")


@pytest.fixture(autouse=True)
def _configure_postgres_store(pg_conn):
    db_url = _test_db_url()
    reset_store_for_tests(PostgresStore(db_url))
    settings.havcon_store = "postgres"
    settings.havcon_allow_unsigned = 1
    settings.slack_signing_secret = ""
    yield
    reset_store_for_tests(None)


def _bootstrap_schema(conn):
    sql_path = Path(__file__).resolve().parents[2] / "sql" / "01_init_schema.sql"
    with conn.cursor() as cur:
        cur.execute(sql_path.read_text())


def _cleanup_audit_rows(conn, thread_ids: list[str]):
    with conn.cursor() as cur:
        for thread_id in thread_ids:
            cur.execute("DELETE FROM audit_logs WHERE thread_id = %s", (thread_id,))


def test_schema_bootstrap_has_tables_extensions_and_queue(pg_conn):
    _bootstrap_schema(pg_conn)

    with pg_conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name IN ('audit_logs') ORDER BY table_name"
        )
        tables = [r[0] for r in cur.fetchall()]

        cur.execute("SELECT extname FROM pg_extension WHERE extname IN ('pgmq') ORDER BY extname")
        extensions = [r[0] for r in cur.fetchall()]

        cur.execute("SELECT queue_name FROM pgmq.list_queues() WHERE queue_name='remediation_approvals'")
        queue_row = cur.fetchone()

    assert tables == ["audit_logs"]
    assert extensions == ["pgmq"]
    assert queue_row and queue_row[0] == "remediation_approvals"


def test_audit_trail_round_trip_jsonb_and_order(pg_conn):
    _bootstrap_schema(pg_conn)

    thread_id = f"int-audit-{uuid.uuid4().hex[:8]}"
    payload = {
        "kind": "approval",
        "nested": {"cost": {"hourly": 0.19, "monthly": 138.7}, "labels": ["finops", "sre"]},
    }

    event_id = log_audit_event(thread_id=thread_id, actor="tester", action_type="proposal_created", payload=payload)
    uuid.UUID(event_id)

    with pg_conn.cursor() as cur:
        cur.execute(
            "SELECT id::text, action_type, payload FROM audit_logs WHERE thread_id=%s ORDER BY created_at ASC, id ASC",
            (thread_id,),
        )
        rows = cur.fetchall()

    assert len(rows) == 1
    assert rows[0][0] == event_id
    assert rows[0][1] == "proposal_created"
    assert rows[0][2]["nested"]["cost"]["monthly"] == 138.7
    assert rows[0][2]["nested"]["labels"] == ["finops", "sre"]

    _cleanup_audit_rows(pg_conn, [thread_id])


def test_queue_semantics_read_archive_and_unread_retrieval(pg_conn):
    _bootstrap_schema(pg_conn)

    proposal_1 = {"thread_id": f"int-q-{uuid.uuid4().hex[:8]}", "kind": "first"}
    proposal_2 = {"thread_id": f"int-q-{uuid.uuid4().hex[:8]}", "kind": "second"}

    msg_1 = enqueue_remediation_proposal(proposal_1)
    msg_2 = enqueue_remediation_proposal(proposal_2)

    read_1 = read_and_archive_proposal(msg_1)
    read_1_again = read_and_archive_proposal(msg_1)
    read_2 = read_and_archive_proposal(msg_2)

    assert isinstance(msg_1, int) and msg_1 > 0
    assert isinstance(msg_2, int) and msg_2 > msg_1
    assert read_1 == proposal_1
    assert read_1_again is None
    assert read_2 == proposal_2


def test_full_approval_path_records_ordered_audit_rows_against_postgres(pg_conn):
    _bootstrap_schema(pg_conn)
    client = TestClient(app)

    fake_graph = AsyncMock()
    fake_graph.ainvoke = AsyncMock(
        return_value={
            "messages": [
                AIMessage(
                    content="Root cause OOMKilled; projected cost impact $0.19/hr ($138.70/mo); patch memory limit to 768Mi."
                )
            ]
        }
    )

    with patch(
        "src.api.slack_webhook.create_gitops_remediation_pr",
        return_value="https://github.com/org/k8s-gitops/pull/999",
    ) as mock_pr:
        triage = asyncio.run(
            handle_pod_crash_event(
                graph=fake_graph,
                namespace="payments-staging",
                pod_name="ledger-worker-99b",
                deployment_name="ledger-worker",
                reason="OOMKilled",
                estimated_monthly_savings=138.7,
            )
        )

        msg_id = triage["pgmq_msg_id"]
        thread_id = triage["thread_id"]
        payload = json.dumps(
            {
                "user": {"id": "UINT001"},
                "actions": [{"action_id": "approve_remediation", "value": str(msg_id)}],
            }
        )
        response = client.post("/slack/actions", data={"payload": payload})

    assert response.status_code == 200
    assert mock_pr.call_count == 1

    with pg_conn.cursor() as cur:
        cur.execute(
            "SELECT action_type FROM audit_logs WHERE thread_id=%s ORDER BY created_at ASC, id ASC",
            (thread_id,),
        )
        actions = [r[0] for r in cur.fetchall()]

    assert actions[:3] == ["proposal_created", "approved", "pr_opened"]

    _cleanup_audit_rows(pg_conn, [thread_id])


def test_idempotent_double_approval_opens_pr_once(pg_conn):
    _bootstrap_schema(pg_conn)
    client = TestClient(app)

    thread_id = f"int-idemp-{uuid.uuid4().hex[:8]}"
    proposal = {
        "thread_id": thread_id,
        "namespace": "payments-staging",
        "deployment_name": "ledger-worker",
        "pod_name": "ledger-worker-99b",
        "file_path": "helm/values.yaml",
        "proposed_yaml_patch": "resources:\n  requests:\n    cpu: 250m",
        "estimated_monthly_savings": 138.7,
        "analysis": "test",
    }

    msg_id = enqueue_remediation_proposal(proposal)
    log_audit_event(
        thread_id=thread_id,
        actor="supervisor",
        action_type="proposal_created",
        payload={"pgmq_msg_id": msg_id, **proposal},
    )

    payload = json.dumps(
        {
            "user": {"id": "UINT002"},
            "actions": [{"action_id": "approve_remediation", "value": str(msg_id)}],
        }
    )

    with patch(
        "src.api.slack_webhook.create_gitops_remediation_pr",
        return_value="https://github.com/org/k8s-gitops/pull/1000",
    ) as mock_pr:
        resp_1 = client.post("/slack/actions", data={"payload": payload})
        resp_2 = client.post("/slack/actions", data={"payload": payload})

    assert resp_1.status_code == 200
    assert resp_2.status_code == 200
    assert "already processed" in resp_2.json()["text"]
    assert mock_pr.call_count == 1

    with pg_conn.cursor() as cur:
        cur.execute(
            "SELECT action_type FROM audit_logs WHERE thread_id=%s ORDER BY created_at ASC, id ASC",
            (thread_id,),
        )
        actions = [r[0] for r in cur.fetchall()]

    assert actions.count("pr_opened") == 1

    _cleanup_audit_rows(pg_conn, [thread_id])


def test_claim_release_archive_and_recent_audit_against_postgres(pg_conn):
    _bootstrap_schema(pg_conn)
    store = PostgresStore(_test_db_url())

    msg_id = store.enqueue_remediation_proposal({"thread_id": "int-claim", "kind": "x"})
    assert store.claim_proposal(msg_id) == {"thread_id": "int-claim", "kind": "x"}
    assert store.claim_proposal(msg_id) is None  # hidden while claimed
    store.release_proposal(msg_id)
    assert store.claim_proposal(msg_id) is not None  # visible again after release
    store.archive_proposal(msg_id)
    store.release_proposal(msg_id)
    assert store.claim_proposal(msg_id) is None  # archived for good

    ns = f"ns-{uuid.uuid4().hex[:6]}"
    store.log_audit_event("int-recent", "supervisor", "proposal_created", {"namespace": ns, "deployment_name": "w", "reason": "OOMKilled"})
    assert store.count_recent_audit("proposal_created", ns, "w", 60, "OOMKilled") == 1
    assert store.count_recent_audit("proposal_created", ns, "w", 60, "CrashLoopBackOff") == 0
    assert store.count_recent_audit("proposal_created", ns, "other", 60) == 0
    _cleanup_audit_rows(pg_conn, ["int-recent"])
