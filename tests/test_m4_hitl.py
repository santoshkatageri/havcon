import hashlib
import hmac
import json
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.api.slack_webhook import app

client = TestClient(app)


def _signed_headers(secret: str, body: str, timestamp: int | None = None):
    ts = timestamp or int(time.time())
    base = f"v0:{ts}:{body}"
    digest = hmac.new(secret.encode("utf-8"), base.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-Slack-Request-Timestamp": str(ts),
        "X-Slack-Signature": f"v0={digest}",
    }


def test_m4_slack_approve_button_creates_pr_and_logs_audit():
    sample_proposal = {
        "thread_id": "triage-abc123",
        "namespace": "payments-staging",
        "deployment_name": "ledger-worker",
        "pod_name": "ledger-worker-99b",
        "file_path": "helm/values.yaml",
        "proposed_yaml_patch": "resources:\n  requests:\n    cpu: 250m",
        "estimated_monthly_savings": 138.70,
        "analysis": "Over-provisioned CPU requests.",
    }

    slack_payload = json.dumps(
        {
            "user": {"id": "U01234567"},
            "actions": [{"action_id": "approve_remediation", "value": "42"}],
        }
    )

    with (
        patch("src.api.slack_webhook.claim_proposal", return_value=sample_proposal),
        patch("src.api.slack_webhook.archive_proposal") as mock_archive,
        patch(
            "src.api.slack_webhook.create_gitops_remediation_pr",
            return_value="https://github.com/org/k8s-gitops/pull/101",
        ) as mock_pr,
        patch("src.api.slack_webhook.log_audit_event") as mock_audit,
    ):
        response = client.post("/slack/actions", data={"payload": slack_payload})

    assert response.status_code == 200
    body = response.json()
    assert "https://github.com/org/k8s-gitops/pull/101" in body["text"]
    mock_pr.assert_called_once()
    mock_archive.assert_called_once_with(42)
    assert mock_audit.call_count == 2


def test_m4_events_url_verification_echoes_challenge():
    response = client.post("/slack/events", json={"type": "url_verification", "challenge": "abc-123"})
    assert response.status_code == 200
    assert response.json() == {"challenge": "abc-123"}


def test_m4_rejects_bad_signature_when_secret_configured(monkeypatch):
    from src.config import settings

    monkeypatch.setattr(settings, "slack_signing_secret", "topsecret")
    monkeypatch.setattr(settings, "havcon_allow_unsigned", 0)

    body = json.dumps({"type": "url_verification", "challenge": "abc"})
    bad_headers = {
        "X-Slack-Request-Timestamp": str(int(time.time())),
        "X-Slack-Signature": "v0=badsignature",
        "Content-Type": "application/json",
    }
    response = client.post("/slack/events", data=body, headers=bad_headers)
    assert response.status_code == 401


def test_m4_accepts_valid_signature_when_secret_configured(monkeypatch):
    from src.config import settings

    secret = "topsecret"
    monkeypatch.setattr(settings, "slack_signing_secret", secret)
    monkeypatch.setattr(settings, "havcon_allow_unsigned", 0)

    body = json.dumps({"type": "url_verification", "challenge": "good"})
    headers = _signed_headers(secret, body)
    headers["Content-Type"] = "application/json"

    response = client.post("/slack/events", data=body, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"challenge": "good"}
