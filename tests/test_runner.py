"""Offline proof for simulated runner leases. Fake clock, synthetic fixtures, no credentials or providers."""

import dataclasses
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from src.domain.approval import (
    Approval,
    ApprovalExpired,
    ApprovalRequest,
    ApprovalVerifier,
    ReviewerContext,
    decision_digest,
)
from src.domain.release import Revision, Scope, sha256_digest
from src.services.release import Decision, DecisionState
from src.services.runners import (
    AuthorizedTask,
    Hold,
    Lease,
    LeaseConflict,
    LeaseExpired,
    LeaseLost,
    NotRunnerOwner,
    Runner,
    RunnerError,
    RunnerKind,
    RunnerLeases,
    RunnerRevoked,
    RunnerScopeMismatch,
    StaleFence,
    UnknownRunner,
    UntrustedTask,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
ORG = UUID("aaaaaaaa-1111-4111-8111-111111111111")
PROJ = UUID("22222222-2222-4222-8222-222222222222")
OTHER_PROJ = UUID("33333333-3333-4333-8333-333333333333")
OTHER_ORG = UUID("bbbbbbbb-1111-4111-8111-111111111111")
SCOPE = Scope(ORG, PROJ, "staging", "payments-api")
OTHER_TARGET = dataclasses.replace(SCOPE, target_id="ledger-api")
PLAN = b'{"resource":"payments-api","replicas":3}\n'
REV = Revision("a" * 40, "b" * 40, "sha256:" + "1" * 64, sha256_digest(PLAN))
POLICY = "sha256:" + "9" * 64
TASK_ID = UUID("66666666-6666-4666-8666-666666666666")
REQUEST_ID = UUID("44444444-4444-4444-8444-444444444444")

PERSONAL = Runner("dev-laptop", RunnerKind.PERSONAL, ORG, PROJ, owner_id="bob")
MANAGED = Runner("pool-1", RunnerKind.MANAGED, ORG, PROJ, scopes=frozenset({SCOPE}))
FOREIGN = Runner("pool-x", RunnerKind.MANAGED, OTHER_ORG, PROJ,
                 scopes=frozenset({dataclasses.replace(SCOPE, org_id=OTHER_ORG)}))
CAROL = ReviewerContext("carol", frozenset({SCOPE}))


def make_grant(verifier, scope=SCOPE, request_id=REQUEST_ID, proposer="bob"):
    decision = Decision(DecisionState.REVIEW_READY, (), (UUID("55555555-5555-4555-8555-555555555555"),),
                        POLICY, NOW + timedelta(minutes=30), scope, REV)
    req = ApprovalRequest(request_id, scope, REV, "deploy", "bob", proposer, decision_digest(decision), POLICY,
                          NOW + timedelta(minutes=20))
    appr = Approval(req.id, scope, REV, "deploy", "bob", "alice", req.decision_digest, POLICY,
                    NOW + timedelta(minutes=10))
    return verifier.verify(req, appr, PLAN, decision, ReviewerContext("alice", frozenset({scope})))


@pytest.fixture
def clock():
    return [NOW]


@pytest.fixture
def verifier(clock):
    return ApprovalVerifier(clock=lambda: clock[0])


def service(clock, verifier, reviewers=(CAROL,), capacity=None, runners=(PERSONAL, MANAGED, FOREIGN)):
    return RunnerLeases(lambda: clock[0], verifier, {r.runner_id: r for r in runners}, reviewers,
                        capacity if capacity is not None else {"carol": 5})


@pytest.mark.parametrize("runner_id", ["dev-laptop", "pool-1"])
def test_both_runner_kinds_lease_within_grant_scope_and_expiry(clock, verifier, runner_id):
    grant = make_grant(verifier)
    svc = service(clock, verifier)
    lease = svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), runner_id)
    assert lease == Lease(TASK_ID, runner_id, 1, NOW + timedelta(minutes=5))
    assert svc.validate(lease, runner_id) == grant.scope
    clock[0] = NOW + timedelta(minutes=5)
    with pytest.raises(LeaseExpired):
        svc.validate(lease, runner_id)


def test_lease_never_outlives_grant(clock, verifier):
    grant = make_grant(verifier)
    svc = dataclasses.replace(service(clock, verifier), ttl=timedelta(hours=1))
    lease = svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1")
    assert lease.expires_at == grant.expires_at == NOW + timedelta(minutes=10)
    clock[0] = grant.expires_at
    with pytest.raises(ApprovalExpired):
        svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1")


def test_grant_cannot_authorize_a_second_task(clock, verifier):
    grant = make_grant(verifier)
    svc = service(clock, verifier)
    svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1")
    with pytest.raises(UntrustedTask):
        svc.lease(AuthorizedTask(UUID(int=7), grant, "bob"), "pool-1")


def test_personal_runner_serves_only_its_owner(clock, verifier):
    svc = service(clock, verifier)
    with pytest.raises(NotRunnerOwner):
        svc.lease(AuthorizedTask(TASK_ID, make_grant(verifier), "mallory"), "dev-laptop")


def test_project_tenant_and_target_isolation(clock, verifier):
    other_project = Runner("dev-2", RunnerKind.PERSONAL, ORG, OTHER_PROJ, owner_id="bob")
    svc = service(clock, verifier, runners=(PERSONAL, MANAGED, FOREIGN, other_project))
    task = AuthorizedTask(TASK_ID, make_grant(verifier), "bob")
    for runner_id in ("pool-x", "dev-2"):
        with pytest.raises(RunnerScopeMismatch):
            svc.lease(task, runner_id)
    other = make_grant(verifier, OTHER_TARGET, UUID("77777777-7777-4777-8777-777777777777"))
    with pytest.raises(RunnerScopeMismatch):
        svc.lease(AuthorizedTask(UUID(int=8), other, "bob"), "pool-1")


def test_unissued_or_altered_grant_is_rejected(clock, verifier):
    grant = make_grant(verifier)
    svc = service(clock, verifier)
    for forged in (dataclasses.replace(grant, scope=OTHER_TARGET), dataclasses.replace(grant, action="delete")):
        with pytest.raises(UntrustedTask):
            svc.lease(AuthorizedTask(TASK_ID, forged, "bob"), "pool-1")
    with pytest.raises(UntrustedTask):
        service(clock, ApprovalVerifier(clock=lambda: clock[0])).lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1")


def test_revoked_device_loses_lease_and_cannot_relet(clock, verifier):
    svc = service(clock, verifier)
    task = AuthorizedTask(TASK_ID, make_grant(verifier), "bob")
    lease = svc.lease(task, "dev-laptop")
    svc.revoke("dev-laptop")
    with pytest.raises(RunnerRevoked):
        svc.validate(lease, "dev-laptop")
    with pytest.raises(RunnerRevoked):
        svc.lease(task, "dev-laptop")
    assert svc.lease(task, "pool-1").fence == 2


def test_stale_fence_rejected_after_relet(clock, verifier):
    svc = service(clock, verifier)
    task = AuthorizedTask(TASK_ID, make_grant(verifier), "bob")
    first = svc.lease(task, "pool-1")
    with pytest.raises(LeaseConflict):
        svc.lease(task, "pool-1")
    clock[0] = NOW + timedelta(minutes=6)
    second = svc.lease(task, "pool-1")
    assert second.fence == first.fence + 1
    with pytest.raises(StaleFence):
        svc.validate(first, "pool-1")
    with pytest.raises(StaleFence):
        svc.validate(dataclasses.replace(second, fence=second.fence + 1), "pool-1")
    with pytest.raises(LeaseLost):
        svc.validate(dataclasses.replace(second, expires_at=NOW + timedelta(hours=1)), "pool-1")
    assert svc.validate(second, "pool-1") == SCOPE


def test_reviewer_exhaustion_holds_without_relaxing_independence(clock, verifier):
    grant = make_grant(verifier)
    second = make_grant(verifier, request_id=UUID("88888888-8888-4888-8888-888888888888"))
    # Only non-independent or out-of-scope reviewers remain; carol is out of capacity.
    reviewers = (ReviewerContext("bob", frozenset({SCOPE})), CAROL, ReviewerContext("dave", frozenset({OTHER_TARGET})))
    svc = service(clock, verifier, reviewers=reviewers, capacity={"bob": 9, "carol": 1, "dave": 9})
    assert isinstance(svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1"), Lease)
    held = svc.lease(AuthorizedTask(UUID(int=9), second, "bob"), "pool-1")
    assert held == Hold(UUID(int=9), "no independent reviewer available")
    assert svc.holds == (held,)
    with pytest.raises(LeaseLost):
        svc.validate(Lease(UUID(int=9), "pool-1", 1, NOW + timedelta(minutes=5)), "pool-1")
    # The hold bound nothing: the held grant still cannot be smuggled under the leased task's id.
    with pytest.raises(UntrustedTask):
        svc.lease(AuthorizedTask(TASK_ID, second, "bob"), "pool-1")


def test_proposer_distinct_from_actor_cannot_review_the_task(clock, verifier):
    grant = make_grant(verifier, proposer="carol")
    assert (grant.proposer_id, grant.actor_id) == ("carol", "bob")
    # carol, the proposer, is the only in-scope reviewer with capacity.
    svc = service(clock, verifier, reviewers=(CAROL,), capacity={"carol": 5})
    held = svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1")
    assert held == Hold(TASK_ID, "no independent reviewer available")
    assert svc.holds == (held,)
    with pytest.raises(LeaseLost):
        svc.validate(Lease(TASK_ID, "pool-1", 1, NOW + timedelta(minutes=5)), "pool-1")
    # An independent in-scope reviewer still lets the same task proceed.
    svc = service(clock, verifier, reviewers=(CAROL, ReviewerContext("dave", frozenset({SCOPE}))),
                  capacity={"carol": 5, "dave": 1})
    assert isinstance(svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1"), Lease)


def test_only_the_complete_issued_grant_is_trusted(clock, verifier):
    grant = make_grant(verifier)
    svc = service(clock, verifier)
    forged = (
        dataclasses.replace(grant, revision=dataclasses.replace(REV, ops_sha="c" * 40)),
        dataclasses.replace(grant, revision=dataclasses.replace(REV, artifact_digest="sha256:" + "2" * 64)),
        dataclasses.replace(grant, expires_at=grant.expires_at + timedelta(hours=1)),
        dataclasses.replace(grant, grant_id=UUID(int=1)),
        dataclasses.replace(grant, approver_id="carol"),
        dataclasses.replace(grant, proposer_id="erin"),
    )
    for item in forged:
        assert not verifier.is_issued(item)
        with pytest.raises(UntrustedTask):
            svc.lease(AuthorizedTask(TASK_ID, item, "bob"), "pool-1")
    assert verifier.is_issued(grant)
    assert verifier.outcomes[-1].result == "allowed"


def test_task_grant_and_submitter_stay_bound(clock, verifier):
    grant = make_grant(verifier)
    other = make_grant(verifier, request_id=UUID("99999999-9999-4999-8999-999999999999"))
    svc = service(clock, verifier)
    with pytest.raises(UntrustedTask):  # submitter must be the grant's actor, on managed runners too
        svc.lease(AuthorizedTask(TASK_ID, grant, "mallory"), "pool-1")
    svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1")
    clock[0] = NOW + timedelta(minutes=6)
    with pytest.raises(UntrustedTask):  # task id cannot be reassigned to a different grant
        svc.lease(AuthorizedTask(TASK_ID, other, "bob"), "pool-1")
    assert svc.lease(AuthorizedTask(TASK_ID, grant, "bob"), "pool-1").fence == 2


def test_validate_requires_the_authenticated_leased_runner(clock, verifier):
    svc = service(clock, verifier)
    lease = svc.lease(AuthorizedTask(TASK_ID, make_grant(verifier), "bob"), "pool-1")
    with pytest.raises(LeaseLost):
        svc.validate(lease, "dev-laptop")
    with pytest.raises(UnknownRunner):
        svc.validate(lease, "ghost")
    svc.revoke("dev-laptop")
    with pytest.raises(RunnerRevoked):
        svc.validate(lease, "dev-laptop")
    assert svc.validate(lease, "pool-1") == SCOPE


@pytest.mark.parametrize("ttl", [timedelta(0), timedelta(seconds=-1)])
def test_nonpositive_ttl_is_refused(clock, verifier, ttl):
    with pytest.raises(RunnerError):
        dataclasses.replace(service(clock, verifier), ttl=ttl)
