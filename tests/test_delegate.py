"""Offline proof for pinned operation delegation. Fake clock, fake executor, synthetic fixtures only."""

import dataclasses
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from src.adapters.operations import (
    FakeOperationsAdapter,
    IdempotencyConflict,
    PinnedWorkflows,
    UntrustedWrapper,
    WorkflowRef,
)
from src.domain.approval import (
    Approval,
    ApprovalExpired,
    ApprovalRequest,
    ApprovalVerifier,
    ReviewerContext,
    decision_digest,
)
from src.domain.release import Revision, Scope, sha256_digest
from src.services.delegation import (
    DelegationRequest,
    Delegator,
    OutcomeUnknown,
    PlanMismatch,
    UntrustedGrant,
    idempotency_key,
)
from src.services.release import Decision, DecisionState

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
ORG = UUID("aaaaaaaa-1111-4111-8111-111111111111")
PROJ = UUID("22222222-2222-4222-8222-222222222222")
SCOPE = Scope(ORG, PROJ, "staging", "payments-api")
OTHER = dataclasses.replace(SCOPE, target_id="ledger-api")
PLAN = b'{"resource":"payments-api","replicas":3}\n'
REV = Revision("a" * 40, "b" * 40, "sha256:" + "1" * 64, sha256_digest(PLAN))
POLICY = "sha256:" + "9" * 64
REQ_ID = UUID("44444444-4444-4444-8444-444444444444")
PINNED = WorkflowRef("ship-boring-ops", "terraform-apply", REV.ops_sha)  # pipelines live in the ops repo
MOVED = WorkflowRef("ship-boring-ops", "terraform-apply-v2", REV.ops_sha)  # reconfigured pin, same revision


def make_grant(verifier, request_id=REQ_ID, scope=SCOPE):
    decision = Decision(DecisionState.REVIEW_READY, (), (UUID("55555555-5555-4555-8555-555555555555"),),
                        POLICY, NOW + timedelta(minutes=30), scope, REV)
    req = ApprovalRequest(request_id, scope, REV, "deploy", "bob", "bob", decision_digest(decision), POLICY,
                          NOW + timedelta(minutes=20))
    appr = Approval(req.id, scope, REV, "deploy", "bob", "alice", req.decision_digest, POLICY,
                    NOW + timedelta(minutes=10))
    return verifier.verify(req, appr, PLAN, decision, ReviewerContext("alice", frozenset({scope})))


@pytest.fixture
def env():
    clock = [NOW]
    verifier = ApprovalVerifier(lambda: clock[0])
    adapter = FakeOperationsAdapter()
    delegator = Delegator(lambda: clock[0], verifier,
                          PinnedWorkflows({(SCOPE, "deploy"): PINNED, (OTHER, "deploy"): PINNED}), adapter)
    grant = make_grant(verifier)
    return clock, verifier, adapter, delegator, DelegationRequest(REQ_ID, grant, PINNED, "bob")


def test_dispatches_one_pinned_job(env):
    _, _, adapter, delegator, req = env
    out = delegator.delegate(req, PLAN)
    assert out.run_id == adapter.jobs[0].run_id and len(adapter.jobs) == 1
    job = adapter.jobs[0].spec
    assert (job.workflow, job.scope, job.revision, job.action) == (PINNED, SCOPE, REV, "deploy")
    assert out.idempotency_key == job.idempotency_key == idempotency_key(req)


def test_replay_creates_one_external_job(env):
    clock, _, adapter, delegator, req = env
    first = delegator.delegate(req, PLAN)
    clock[0] = NOW + timedelta(hours=1)  # even after expiry a replay only returns the known run
    assert delegator.delegate(req, PLAN) == first
    assert len(adapter.jobs) == 1 and adapter.submit_calls == 1


def test_key_is_stable_and_scoped():
    verifier = ApprovalVerifier(lambda: NOW)
    g = make_grant(verifier)
    a = DelegationRequest(REQ_ID, g, PINNED, "bob")
    assert idempotency_key(a) == idempotency_key(DelegationRequest(REQ_ID, g, PINNED, "bob"))
    g2 = make_grant(verifier, UUID("77777777-7777-4777-8777-777777777777"))
    assert idempotency_key(a) != idempotency_key(DelegationRequest(g2.request_id, g2, PINNED, "bob"))
    assert idempotency_key(a) != idempotency_key(
        DelegationRequest(REQ_ID, dataclasses.replace(g, scope=OTHER), PINNED, "bob"))
    assert idempotency_key(a) == idempotency_key(dataclasses.replace(a, workflow=MOVED))  # config-independent


def test_concurrent_delegators_share_one_job(env):
    clock, verifier, adapter, _, req = env
    barrier, seen, lookup = threading.Barrier(2, timeout=5), set(), adapter.lookup

    def racing_lookup(key):  # both pre-submit lookups confirm absence before either submits
        if threading.get_ident() not in seen:
            seen.add(threading.get_ident())
            result = lookup(key)
            barrier.wait()
            return result
        return lookup(key)
    adapter.lookup = racing_lookup
    a, b = (Delegator(lambda: clock[0], verifier, PinnedWorkflows({(SCOPE, "deploy"): PINNED}), adapter)
            for _ in range(2))
    with ThreadPoolExecutor(2) as pool:
        outs = [f.result() for f in [pool.submit(d.delegate, req, PLAN) for d in (a, b)]]
    assert adapter.submit_calls == 2 and len(adapter.jobs) == 1
    assert outs[0] == outs[1] and outs[0].run_id == adapter.jobs[0].run_id


def test_changed_pinned_ref_cannot_open_second_job_for_used_grant(env):
    clock, verifier, adapter, delegator, req = env
    first = delegator.delegate(req, PLAN)
    moved = PinnedWorkflows({(SCOPE, "deploy"): MOVED})
    delegator.workflows = moved  # same instance: cached spec conflicts, held
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(dataclasses.replace(req, workflow=MOVED), PLAN)
    fresh = Delegator(lambda: clock[0], verifier, moved, adapter)  # restart: executor spec conflicts, held
    with pytest.raises(OutcomeUnknown):
        fresh.delegate(dataclasses.replace(req, workflow=MOVED), PLAN)
    assert adapter.submit_calls == 1 and len(adapter.jobs) == 1 and adapter.jobs[0].run_id == first.run_id


def test_fake_adapter_submit_is_idempotent_by_key(env):
    _, _, adapter, delegator, req = env
    out = delegator.delegate(req, PLAN)
    spec = adapter.jobs[0].spec
    assert adapter.submit(spec) == out.run_id
    with pytest.raises(IdempotencyConflict):
        adapter.submit(dataclasses.replace(spec, workflow=MOVED))
    assert len(adapter.jobs) == 1


def test_workflow_commit_must_be_approved_ops_revision(env):
    clock, verifier, adapter, _, req = env
    stale = WorkflowRef("ship-boring-ops", "terraform-apply", "c" * 40)
    delegator = Delegator(lambda: clock[0], verifier, PinnedWorkflows({(SCOPE, "deploy"): stale}), adapter)
    with pytest.raises(UntrustedWrapper):
        delegator.delegate(dataclasses.replace(req, workflow=stale), PLAN)
    assert adapter.submit_calls == 0 and adapter.lookup_calls == 0


def test_lost_ack_reconciles_by_lookup_without_duplicate(env):
    _, _, adapter, delegator, req = env
    adapter.drop_ack = 1
    out = delegator.delegate(req, PLAN)
    assert adapter.submit_calls == 1 and adapter.lookup_calls == 2 and len(adapter.jobs) == 1
    assert out.run_id == adapter.jobs[0].run_id
    assert delegator.delegate(req, PLAN) == out and len(adapter.jobs) == 1


def test_lost_ack_with_failed_lookup_fails_closed_then_reconciles(env):
    clock, _, adapter, delegator, req = env
    adapter.drop_ack = 1
    original = adapter.submit

    def submit_then_fail_lookup(spec):
        adapter.fail_lookup = 1  # the pre-submit lookup succeeded; the post-AckLost one fails
        return original(spec)
    adapter.submit = submit_then_fail_lookup
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)
    clock[0] = NOW + timedelta(hours=1)  # grant expired, but reconciliation still finds the job
    out = delegator.delegate(req, PLAN)
    assert out.run_id == adapter.jobs[0].run_id
    assert adapter.submit_calls == 1 and len(adapter.jobs) == 1


def test_uncertain_lookup_failure_never_resubmits(env):
    _, _, adapter, delegator, req = env
    adapter.fail_submit = 1
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)
    adapter.fail_lookup = 2
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)
    assert adapter.submit_calls == 1 and adapter.lookup_calls == 3


def test_confirmed_absent_retries_once(env):
    _, _, adapter, delegator, req = env
    adapter.fail_submit = 1
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)
    out = delegator.delegate(req, PLAN)
    assert adapter.lookup_calls == 2 and adapter.submit_calls == 2 and len(adapter.jobs) == 1
    assert out.run_id == adapter.jobs[0].run_id


def test_restarted_delegator_reconciles_instead_of_duplicating(env):
    clock, verifier, adapter, delegator, req = env
    first = delegator.delegate(req, PLAN)
    fresh = Delegator(lambda: clock[0], verifier, PinnedWorkflows({(SCOPE, "deploy"): PINNED}), adapter)
    assert fresh.delegate(req, PLAN) == first
    assert adapter.submit_calls == 1 and len(adapter.jobs) == 1


def test_pinned_mapping_is_snapshotted(env):
    clock, verifier, adapter, _, req = env
    allowed = {(SCOPE, "deploy"): PINNED}
    delegator = Delegator(lambda: clock[0], verifier, PinnedWorkflows(allowed), adapter)
    evil = WorkflowRef("evil-wrapper", "terraform-apply", REV.ops_sha)
    allowed[(SCOPE, "deploy")] = evil
    with pytest.raises(UntrustedWrapper):
        delegator.delegate(dataclasses.replace(req, workflow=evil), PLAN)
    assert adapter.submit_calls == 0


def test_uncertain_and_expired_does_not_resubmit(env):
    clock, _, adapter, delegator, req = env
    adapter.fail_submit = 1
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)
    clock[0] = NOW + timedelta(minutes=10)
    with pytest.raises(ApprovalExpired):
        delegator.delegate(req, PLAN)
    assert adapter.submit_calls == 1 and adapter.jobs == []


def test_mismatched_job_under_key_is_outcome_unknown(env):
    _, _, adapter, delegator, req = env
    adapter.drop_ack = 1
    original = adapter.submit

    def tamper(spec):
        return original(dataclasses.replace(spec, action="destroy"))
    adapter.submit = tamper
    with pytest.raises(OutcomeUnknown):
        delegator.delegate(req, PLAN)


@pytest.mark.parametrize("workflow", [
    WorkflowRef("evil-wrapper", "terraform-apply", REV.ops_sha),
    WorkflowRef("ship-boring-ops", "terraform-destroy", REV.ops_sha),
    WorkflowRef("ship-boring-ops", "terraform-apply", "d" * 40),
])
def test_untrusted_wrapper_gets_no_dispatch(env, workflow):
    _, _, adapter, delegator, req = env
    with pytest.raises(UntrustedWrapper):
        delegator.delegate(dataclasses.replace(req, workflow=workflow), PLAN)
    assert adapter.submit_calls == 0 and adapter.lookup_calls == 0
    assert delegator.delegate(req, PLAN).run_id  # the denial consumed nothing


@pytest.mark.parametrize("ref", ["main", "v1.2.3", "C" * 40, "c" * 39])
def test_floating_refs_are_unrepresentable(ref):
    with pytest.raises(UntrustedWrapper):
        WorkflowRef("ship-boring-ops", "terraform-apply", ref)


def test_unlisted_scope_rejected(env):
    clock, verifier, adapter, _, _ = env
    delegator = Delegator(lambda: clock[0], verifier, PinnedWorkflows({(OTHER, "deploy"): PINNED}), adapter)
    with pytest.raises(UntrustedWrapper):
        delegator.delegate(env[4], PLAN)
    assert adapter.submit_calls == 0


def test_expired_grant_rejected_before_dispatch(env):
    clock, _, adapter, delegator, req = env
    clock[0] = req.grant.expires_at
    with pytest.raises(ApprovalExpired):
        delegator.delegate(req, PLAN)
    assert adapter.submit_calls == 0 and adapter.lookup_calls == 0


def test_forged_or_altered_grant_rejected(env):
    _, _, adapter, delegator, req = env
    for name, value in (("scope", OTHER), ("action", "destroy"), ("actor_id", "mallory"),
                         ("expires_at", NOW + timedelta(days=1)),
                         ("revision", dataclasses.replace(REV, ops_sha="e" * 40))):
        bad = dataclasses.replace(req, grant=dataclasses.replace(req.grant, **{name: value}))
        with pytest.raises(UntrustedGrant):
            delegator.delegate(bad, PLAN)
    assert adapter.submit_calls == 0


def test_wrong_actor_request_or_plan_rejected(env):
    _, _, adapter, delegator, req = env
    with pytest.raises(UntrustedGrant):
        delegator.delegate(dataclasses.replace(req, principal_id="alice"), PLAN)
    with pytest.raises(UntrustedGrant):
        delegator.delegate(dataclasses.replace(req, request_id=UUID(int=1)), PLAN)
    with pytest.raises(PlanMismatch):
        delegator.delegate(req, PLAN.replace(b"3", b"4"))
    assert adapter.submit_calls == 0
