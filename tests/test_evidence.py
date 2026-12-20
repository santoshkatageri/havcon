"""Offline proof for release evidence verification and ingestion. Synthetic fixtures only."""

import dataclasses
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from src.domain.release import (DIGEST_HEADER, SIGNATURE_HEADER, EvidenceConflict, EvidenceVerifier,
                                InMemoryEvidenceStore, InvalidEvidence, Scope, ScopeMismatch, sha256_digest)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
ORG = UUID("aaaaaaaa-1111-4111-8111-111111111111")
PROJECT = UUID("22222222-2222-4222-8222-222222222222")
SCOPE = Scope(ORG, PROJECT, "staging", "payments-api")
OTHER_SCOPE = Scope(ORG, UUID("33333333-3333-4333-8333-333333333333"), "staging", "payments-api")
EVIDENCE = "sha256:" + "e" * 64
FAKE_KEYS = {"github-actions": b"fake-key-github", "jenkins": b"fake-key-jenkins"}  # test-only, not credentials


def mac(source, raw):
    return hmac.new(FAKE_KEYS[source], raw, hashlib.sha256).hexdigest()


def fake_verify(payload, signature):
    source, _, given = signature.partition(":")
    return source if source in FAKE_KEYS and hmac.compare_digest(given, mac(source, payload)) else None


def body(**overrides):
    return {
        "schema_version": 1, "source": "github-actions", "run_id": "run-42", "attempt": 3,
        "event_id": "evt-b3-deploy", "observed_at": "2026-01-01T11:59:00Z", "identity_id": "release-bot",
        "scope": {"org_id": str(ORG), "project_id": str(PROJECT), "environment": "staging", "target_id": "payments-api"},
        "revision": {"source_sha": "a" * 40, "ops_sha": "b" * 40,
                     "artifact_digest": "sha256:" + "c" * 64, "plan_digest": "sha256:" + "d" * 64},
        "signal": "deploy", "result": "failure", "evidence_digest": EVIDENCE, **overrides,
    }


def part(section, **changes):
    return {section: {**body()[section], **changes}}


def encode(data):
    return json.dumps(data, sort_keys=True).encode()


def signed(raw, source="github-actions"):
    return {DIGEST_HEADER: sha256_digest(raw), SIGNATURE_HEADER: f"{source}:{mac(source, raw)}"}


VERIFIER = EvidenceVerifier(
    verify_signature=fake_verify, clock=lambda: NOW,
    authorized_scopes={"github-actions": frozenset({SCOPE}), "jenkins": frozenset({OTHER_SCOPE})},
)


def verified(**overrides):
    raw = encode(body(**overrides))
    return VERIFIER.verify_event(raw, signed(raw))


def test_valid_event_binds_source_scope_revision_and_both_digests():
    raw = encode(body())
    event = VERIFIER.verify_event(raw, {k.upper(): v for k, v in signed(raw).items()})
    assert (event.source, event.scope, event.run_id, event.attempt) == ("github-actions", SCOPE, "run-42", 3)
    assert event.revision.artifact_digest == "sha256:" + "c" * 64
    assert event.observed_at == NOW - timedelta(minutes=1)
    assert event.payload_digest == sha256_digest(raw) != event.evidence_digest == EVIDENCE


def test_models_are_immutable_and_digests_stay_distinct():
    event = verified()
    for target, attr in [(event, "result"), (event.scope, "target_id"), (event.revision, "source_sha")]:
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(target, attr, "x")
    with pytest.raises(InvalidEvidence, match="evidence_digest"):
        dataclasses.replace(event, evidence_digest=event.payload_digest)


def test_rejects_altered_digest_and_altered_body():
    raw, tampered = encode(body()), encode(body(result="success"))
    with pytest.raises(InvalidEvidence, match="digest"):
        VERIFIER.verify_event(raw, {**signed(raw), DIGEST_HEADER: "sha256:" + "0" * 64})
    with pytest.raises(InvalidEvidence, match="signature"):  # digest recomputed, signature still over raw
        VERIFIER.verify_event(tampered, {**signed(raw), DIGEST_HEADER: sha256_digest(tampered)})


@pytest.mark.parametrize("signature", ["", "github-actions:" + "0" * 64, "unknown:abc", "garbage"])
def test_rejects_bad_or_missing_signature_and_fails_closed(signature):
    raw = encode(body())
    with pytest.raises(InvalidEvidence, match="signature"):
        VERIFIER.verify_event(raw, {**signed(raw), SIGNATURE_HEADER: signature})
    with pytest.raises(InvalidEvidence, match="signature"):  # verifier outage
        dataclasses.replace(VERIFIER, verify_signature=lambda *_: 1 / 0).verify_event(raw, signed(raw))


@pytest.mark.parametrize("stamp, message", [("11:54:59", "replay window"), ("12:00:31", "future")])
def test_rejects_stale_and_future_but_keeps_window_boundaries(stamp, message):
    with pytest.raises(InvalidEvidence, match=message):
        verified(observed_at=f"2026-01-01T{stamp}Z")
    assert verified(observed_at="2026-01-01T11:55:00Z").observed_at == NOW - timedelta(minutes=5)
    assert verified(observed_at="2026-01-01T12:00:30Z").observed_at == NOW + timedelta(seconds=30)


@pytest.mark.parametrize("field, value", [("target_id", "ledger-api"), ("environment", "production"),
                                          ("project_id", str(OTHER_SCOPE.project_id)), ("org_id", "4" * 8 + str(ORG)[8:])])
def test_rejects_unauthorized_scope(field, value):
    with pytest.raises(ScopeMismatch):
        verified(**part("scope", **{field: value}))


def test_source_claim_must_match_signer_and_signer_scope():
    raw = encode(body(source="jenkins"))
    with pytest.raises(InvalidEvidence, match="authenticated signer"):
        VERIFIER.verify_event(raw, signed(raw, "github-actions"))
    with pytest.raises(ScopeMismatch):  # jenkins is authenticated but not authorized for SCOPE
        VERIFIER.verify_event(raw, signed(raw, "jenkins"))


@pytest.mark.parametrize("raw", [
    b"not json", b"\xff\xfe", encode([body()]), encode({k: v for k, v in body().items() if k != "identity_id"}),
    encode(body(permissions=["admin"])), encode(body(schema_version=2)), encode(body(schema_version=True)),
    encode(body(attempt="3")), encode(body(attempt=True)), encode(body(attempt=0)),
    encode(body(observed_at="2026-01-01T11:59:00")), encode(body(observed_at="2026-01-01T13:59:00+02:00")),
    encode(body(observed_at="yesterday")), encode(body(evidence_digest="md5:abc")),
    encode(body(result="")), encode(body(signal=" deploy")),
    encode(body(**part("scope", org_id="not-a-uuid"))), encode(body(**part("scope", org_id=str(ORG).upper()))),
    encode(body(**part("scope", tenant="other"))), encode(body(**part("revision", source_sha="main"))),
    encode(body(**part("revision", plan_digest=None))), b'{"schema_version": 1, "schema_version": 1}',
])
def test_rejects_invalid_schema(raw):
    with pytest.raises(InvalidEvidence):
        VERIFIER.verify_event(raw, signed(raw))


def test_exact_replay_is_noop_and_conflict_is_quarantined_without_mutation():
    store, original, conflict = InMemoryEvidenceStore(), verified(), verified(result="success")
    evidence_id = store.ingest(original)
    assert store.ingest(verified()) == evidence_id and store.quarantined == ()
    with pytest.raises(EvidenceConflict) as caught:
        store.ingest(conflict)
    assert caught.value.existing_id == evidence_id
    assert store.accepted == (original,) and store.accepted[0].result == "failure"
    assert [q.observation for q in store.quarantined] == [conflict]


def test_attempt_rebound_to_different_revision_is_quarantined():
    store, original = InMemoryEvidenceStore(), verified()
    store.ingest(original)
    conflict = verified(event_id="evt-b3-probe", **part("revision", artifact_digest="sha256:" + "9" * 64))
    with pytest.raises(EvidenceConflict, match="revision"):
        store.ingest(conflict)
    assert store.accepted == (original,) and store.quarantined[0].observation == conflict


def test_distinct_events_for_same_attempt_are_kept_and_key_includes_scope_and_source():
    store, event = InMemoryEvidenceStore(), verified()
    assert store.ingest(event) != store.ingest(verified(event_id="evt-b3-access", signal="access"))
    assert len(store.accepted) == 2
    ids = {InMemoryEvidenceStore.evidence_id(e) for e in
           (event, dataclasses.replace(event, scope=OTHER_SCOPE), dataclasses.replace(event, source="jenkins"))}
    assert len(ids) == 3
    with pytest.raises(InvalidEvidence):
        store.ingest(body())
