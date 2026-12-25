"""Offline proof for single-use approval binding. Synthetic fixtures, fake clock, no credentials."""

import dataclasses
import threading
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from src.domain.approval import (
    Approval, ApprovalExpired, ApprovalMismatch, ApprovalReplayed, ApprovalRequest, ApprovalVerifier,
    ReviewerContext, SelfApproval, UntrustedApprover, decision_digest, subject_digest,
)
from src.domain.release import Observation, Revision, Scope, sha256_digest
from src.services.release import PASSING, Decision, DecisionState, evaluate

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
SCOPE = Scope(UUID("aaaaaaaa-1111-4111-8111-111111111111"), UUID("22222222-2222-4222-8222-222222222222"),
              "staging", "payments-api")
OTHER_TARGET = dataclasses.replace(SCOPE, target_id="ledger-api")
PLAN = b'{"resource":"payments-api","replicas":3}\n'
REV = Revision("a" * 40, "b" * 40, "sha256:" + "1" * 64, sha256_digest(PLAN))
POLICY = "sha256:" + "9" * 64
REQ_ID = UUID("44444444-4444-4444-8444-444444444444")
DECISION = Decision(DecisionState.REVIEW_READY, (), (UUID("55555555-5555-4555-8555-555555555555"),),
                    POLICY, NOW + timedelta(minutes=30), SCOPE, REV)
REVIEWER = ReviewerContext("alice", frozenset({SCOPE, OTHER_TARGET}))


def request(**kw):
    base = dict(id=REQ_ID, scope=SCOPE, revision=REV, action="deploy", actor_id="release-bot",
                proposer_id="bob", decision_digest=decision_digest(DECISION), policy_digest=POLICY,
                expires_at=NOW + timedelta(minutes=20))
    return ApprovalRequest(**{**base, **kw})


def approval(req, **kw):
    base = dict(request_id=req.id, scope=req.scope, revision=req.revision, action=req.action,
                actor_id=req.actor_id, approver_id="alice", decision_digest=req.decision_digest,
                policy_digest=req.policy_digest, expires_at=NOW + timedelta(minutes=10))
    return Approval(**{**base, **kw})


@pytest.fixture
def clock():
    t = [NOW]
    return t


@pytest.fixture
def verifier(clock):
    return ApprovalVerifier(clock=lambda: clock[0])


def test_valid_approval_yields_single_grant_without_credentials(verifier):
    req = request()
    grant = verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)
    assert (grant.request_id, grant.scope, grant.action, grant.actor_id, grant.approver_id) == (
        REQ_ID, SCOPE, "deploy", "release-bot", "alice")
    assert grant.expires_at == NOW + timedelta(minutes=10)
    assert (grant.decision_digest, grant.policy_digest) == (decision_digest(DECISION), POLICY)
    assert not {"token", "secret", "credential", "password"} & {f.name for f in dataclasses.fields(grant)}


def test_one_changed_plan_byte_is_denied(verifier):
    req = request()
    altered = bytes([PLAN[0] ^ 1]) + PLAN[1:]
    with pytest.raises(ApprovalMismatch, match="plan bytes"):
        verifier.verify(req, approval(req), altered, DECISION, REVIEWER)
    assert verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)  # denial did not consume


def test_replay_is_denied(verifier):
    req = request()
    verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)
    with pytest.raises(ApprovalReplayed):
        verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)


def test_concurrent_consumption_yields_exactly_one_grant(verifier):
    req = request()
    appr = approval(req)
    results, barrier = [], threading.Barrier(8)

    def go():
        barrier.wait()
        try:
            results.append(verifier.verify(req, appr, PLAN, DECISION, REVIEWER))
        except ApprovalReplayed as e:
            results.append(e)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8
    assert sum(not isinstance(r, Exception) for r in results) == 1


@pytest.mark.parametrize("advance, req_kw, appr_kw", [
    (timedelta(minutes=10), {}, {}),  # approval expiry boundary
    (timedelta(0), {"expires_at": NOW}, {}),  # request expired
    (timedelta(minutes=31), {"expires_at": NOW + timedelta(hours=1)},
     {"expires_at": NOW + timedelta(hours=1)}),  # only the decision expired
])
def test_expiry_is_denied(verifier, clock, advance, req_kw, appr_kw):
    req = request(**req_kw)
    clock[0] = NOW + advance
    with pytest.raises(ApprovalExpired):
        verifier.verify(req, approval(req, **appr_kw), PLAN, DECISION, REVIEWER)


@pytest.mark.parametrize("field, value", [
    ("scope", OTHER_TARGET),
    ("revision", dataclasses.replace(REV, artifact_digest="sha256:" + "3" * 64)),
    ("action", "rollback"),
    ("actor_id", "other-bot"),
    ("policy_digest", "sha256:" + "8" * 64),
    ("decision_digest", "sha256:" + "7" * 64),
    ("request_id", UUID("66666666-6666-4666-8666-666666666666")),
])
def test_approval_for_different_target_or_action_is_denied(verifier, field, value):
    req = request()
    with pytest.raises(ApprovalMismatch):
        verifier.verify(req, approval(req, **{field: value}), PLAN, DECISION, REVIEWER)


def test_request_bound_to_other_decision_or_policy_is_denied(verifier):
    for d in (dataclasses.replace(DECISION, reasons=("changed",)),
              dataclasses.replace(DECISION, state=DecisionState.HOLD)):
        req = request(decision_digest=decision_digest(d))
        with pytest.raises(ApprovalMismatch):
            verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)
    held = dataclasses.replace(DECISION, state=DecisionState.HOLD)
    req = request(decision_digest=decision_digest(held))
    with pytest.raises(ApprovalMismatch, match="not ready"):
        verifier.verify(req, approval(req), PLAN, held, REVIEWER)
    req = request(policy_digest="sha256:" + "8" * 64)
    with pytest.raises(ApprovalMismatch, match="policy"):
        verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)


@pytest.mark.parametrize("principal", ["bob", "release-bot"])
def test_self_approval_is_denied(verifier, principal):
    req = request()
    reviewer = ReviewerContext(principal, frozenset({SCOPE}))
    with pytest.raises(SelfApproval):
        verifier.verify(req, approval(req, approver_id=principal), PLAN, DECISION, reviewer)


def test_asserted_approver_must_match_trusted_reviewer_context(verifier):
    req = request()
    with pytest.raises(UntrustedApprover):
        verifier.verify(req, approval(req, approver_id="mallory"), PLAN, DECISION, REVIEWER)
    with pytest.raises(UntrustedApprover, match="scope"):
        verifier.verify(req, approval(req), PLAN, DECISION, ReviewerContext("alice", frozenset({OTHER_TARGET})))


OTHER_REV = dataclasses.replace(REV, artifact_digest="sha256:" + "3" * 64)


def _obs(signal, result):
    return Observation("ci", "run-1", 1, f"evt-{signal}", SCOPE, REV, NOW - timedelta(minutes=1), "release-bot",
                       signal, result, "sha256:" + "4" * 64, "sha256:" + "5" * 64)


def test_evaluator_binds_decision_to_input_scope_and_revision_for_both_outcomes():
    held = evaluate(SCOPE, REV, [], NOW, expected_identity="release-bot")
    ready = evaluate(SCOPE, REV, [_obs(s, r) for s, r in PASSING.items()], NOW, expected_identity="release-bot")
    assert (held.state, ready.state) == (DecisionState.HOLD, DecisionState.REVIEW_READY)
    for d in (held, ready):
        assert (d.scope, d.revision) == (SCOPE, REV)
        with pytest.raises(dataclasses.FrozenInstanceError):
            d.scope = OTHER_TARGET


@pytest.mark.parametrize("subject", [{"scope": OTHER_TARGET}, {"revision": OTHER_REV}])
def test_decision_digest_covers_subject(subject):
    assert decision_digest(dataclasses.replace(DECISION, **subject)) != decision_digest(DECISION)


@pytest.mark.parametrize("subject", [{"scope": OTHER_TARGET}, {"revision": OTHER_REV}])
def test_decision_for_other_subject_is_denied_even_with_matching_digest(verifier, subject):
    foreign = dataclasses.replace(DECISION, **subject)
    req = request(decision_digest=decision_digest(foreign))
    with pytest.raises(ApprovalMismatch, match="subject"):
        verifier.verify(req, approval(req), PLAN, foreign, REVIEWER)
    assert verifier.verify(request(), approval(request()), PLAN, DECISION, REVIEWER)  # denial did not consume


def test_outcomes_attribute_allowed_and_denied_without_credentials(verifier):
    req = request()
    verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)
    with pytest.raises(ApprovalReplayed):
        verifier.verify(req, approval(req), PLAN, DECISION, REVIEWER)
    allowed, denied = verifier.outcomes
    assert (allowed.result, denied.result) == ("allowed", "denied:ApprovalReplayed")
    for o in (allowed, denied):
        assert (o.request_id, o.subject_digest, o.decision_digest, o.policy_digest, o.plan_digest,
                o.action, o.target, o.actor_id, o.reviewer_id) == (
            REQ_ID, subject_digest(SCOPE, REV), decision_digest(DECISION), POLICY, REV.plan_digest,
            "deploy", SCOPE, "release-bot", "alice")
    assert not {"token", "secret", "credential", "password"} & {f.name for f in dataclasses.fields(allowed)}
    with pytest.raises(dataclasses.FrozenInstanceError):
        allowed.result = "denied"
