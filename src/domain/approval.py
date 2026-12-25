"""Offline verification of single-use approvals bound to one exact proposed action. Issues no credentials."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid5

from src.domain.release import Revision, Scope, sha256_digest

_GRANT_NAMESPACE = UUID("0b6f3c1e-7a42-5d19-8e6b-2c9f4a7d1e35")


class ApprovalError(ValueError):
    """The approval cannot authorize the request."""


class ApprovalMismatch(ApprovalError):
    """Approval, request, plan bytes or decision disagree."""


class UntrustedApprover(ApprovalError):
    """The verified reviewer context does not match the approval or lacks review rights for the scope."""


class SelfApproval(ApprovalError):
    """The reviewer is the proposer or the intended actor."""


class ApprovalExpired(ApprovalError):
    """The request, approval or decision has expired."""


class ApprovalReplayed(ApprovalError):
    """The request was already consumed."""


class DecisionLike(Protocol):
    """Read-only view; matches the frozen evaluator Decision."""
    @property
    def state(self) -> str: ...
    @property
    def reasons(self) -> Sequence[str]: ...
    @property
    def evidence_ids(self) -> Sequence[UUID]: ...
    @property
    def policy_digest(self) -> str: ...
    @property
    def expires_at(self) -> datetime: ...
    @property
    def scope(self) -> Scope: ...
    @property
    def revision(self) -> Revision: ...


def _subject(scope: Scope, revision: Revision) -> dict[str, str]:
    return {"org_id": str(scope.org_id), "project_id": str(scope.project_id),
            "environment": scope.environment, "target_id": scope.target_id,
            "source_sha": revision.source_sha, "ops_sha": revision.ops_sha,
            "artifact_digest": revision.artifact_digest, "plan_digest": revision.plan_digest}


def subject_digest(scope: Scope, revision: Revision) -> str:
    return sha256_digest(json.dumps(_subject(scope, revision), sort_keys=True).encode())


def decision_digest(decision: DecisionLike) -> str:
    return sha256_digest(json.dumps({
        "subject": _subject(decision.scope, decision.revision),
        "state": str(getattr(decision.state, "value", decision.state)),
        "reasons": list(decision.reasons),
        "evidence_ids": [str(i) for i in decision.evidence_ids],
        "policy_digest": decision.policy_digest,
        "expires_at": decision.expires_at.isoformat(),
    }, sort_keys=True).encode())


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ApprovalError(f"{name} must be a UTC timestamp")
    return value


@dataclass(frozen=True)
class ApprovalRequest:
    id: UUID
    scope: Scope
    revision: Revision
    action: str
    actor_id: str  # principal that will execute the action
    proposer_id: str  # principal that proposed the action
    decision_digest: str
    policy_digest: str
    expires_at: datetime


@dataclass(frozen=True)
class Approval:
    request_id: UUID
    scope: Scope
    revision: Revision
    action: str
    actor_id: str
    approver_id: str
    decision_digest: str
    policy_digest: str
    expires_at: datetime


@dataclass(frozen=True)
class ReviewerContext:
    """Built from verified authentication and authorized configuration, never from the approval itself."""
    principal_id: str
    reviewable: frozenset[Scope]


@dataclass(frozen=True)
class Grant:
    """Record that one request may proceed once. Holds no credential."""
    grant_id: UUID
    request_id: UUID
    scope: Scope
    revision: Revision
    action: str
    actor_id: str
    approver_id: str
    expires_at: datetime
    decision_digest: str
    policy_digest: str
    proposer_id: str  # verified request.proposer_id; must not review the task


@dataclass(frozen=True)
class AuthorizationOutcome:
    """Offline record of one authorization attempt. Holds no credential; written to no sink."""
    request_id: UUID
    subject_digest: str
    decision_digest: str
    policy_digest: str
    plan_digest: str
    action: str
    target: Scope
    actor_id: str
    reviewer_id: str
    result: str  # "allowed" or "denied:<ErrorClass>"


_BOUND = ("scope", "revision", "action", "actor_id", "decision_digest", "policy_digest")


@dataclass
class ApprovalVerifier:
    clock: Callable[[], datetime]
    _consumed: set[UUID] = field(default_factory=set, init=False, repr=False)
    _outcomes: list[AuthorizationOutcome] = field(default_factory=list, init=False, repr=False)
    _issued: dict[UUID, Grant] = field(default_factory=dict, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def outcomes(self) -> tuple[AuthorizationOutcome, ...]:
        with self._lock:
            return tuple(self._outcomes)

    def is_issued(self, grant: Grant) -> bool:
        """True only for the exact, complete Grant this verifier issued."""
        with self._lock:
            return isinstance(grant, Grant) and self._issued.get(grant.grant_id) == grant

    def _record(self, request: ApprovalRequest, reviewer: ReviewerContext, result: str) -> None:
        outcome = AuthorizationOutcome(
            request.id, subject_digest(request.scope, request.revision), request.decision_digest,
            request.policy_digest, request.revision.plan_digest, request.action, request.scope,
            request.actor_id, reviewer.principal_id, result)
        with self._lock:
            self._outcomes.append(outcome)

    def verify(self, request: ApprovalRequest, approval: Approval, plan_bytes: bytes,
               decision: DecisionLike, reviewer: ReviewerContext) -> Grant:
        try:
            grant = self._verify(request, approval, plan_bytes, decision, reviewer)
        except ApprovalError as exc:  # runtime faults propagate unrecorded; they are not decisions
            self._record(request, reviewer, f"denied:{type(exc).__name__}")
            raise
        self._record(request, reviewer, "allowed")
        return grant

    def _verify(self, request: ApprovalRequest, approval: Approval, plan_bytes: bytes,
                decision: DecisionLike, reviewer: ReviewerContext) -> Grant:
        now = _utc(self.clock(), "clock")
        for name, item in (("request", request), ("approval", approval), ("decision", decision)):
            _utc(item.expires_at, f"{name}.expires_at")
        if approval.request_id != request.id:
            raise ApprovalMismatch("approval is for a different request")
        for name in _BOUND:
            if getattr(approval, name) != getattr(request, name):
                raise ApprovalMismatch(f"{name} differs between request and approval")
        if not isinstance(plan_bytes, bytes) or sha256_digest(plan_bytes) != request.revision.plan_digest:
            raise ApprovalMismatch("saved plan bytes do not match the approved plan digest")
        if decision.scope != request.scope or decision.revision != request.revision:
            raise ApprovalMismatch("decision subject differs from the request scope or revision")
        if decision_digest(decision) != request.decision_digest:
            raise ApprovalMismatch("decision digest differs")
        if decision.policy_digest != request.policy_digest:
            raise ApprovalMismatch("policy digest differs")
        if str(getattr(decision.state, "value", decision.state)) != "REVIEW_READY":
            raise ApprovalMismatch("decision is not ready for review")
        if not reviewer.principal_id or approval.approver_id != reviewer.principal_id:
            raise UntrustedApprover("approver does not match the verified reviewer")
        if request.scope not in reviewer.reviewable:
            raise UntrustedApprover("reviewer may not approve this scope")
        if reviewer.principal_id in (request.proposer_id, request.actor_id):
            raise SelfApproval("reviewer must be independent of proposer and actor")
        expires_at = min(request.expires_at, approval.expires_at, decision.expires_at)
        if now >= expires_at:
            raise ApprovalExpired("approval window has closed")
        grant = Grant(uuid5(_GRANT_NAMESPACE, f"{request.id}:{reviewer.principal_id}"), request.id,
                      request.scope, request.revision, request.action, request.actor_id,
                      reviewer.principal_id, expires_at, request.decision_digest, request.policy_digest,
                      request.proposer_id)
        with self._lock:
            if request.id in self._consumed:
                raise ApprovalReplayed("request already consumed")
            self._consumed.add(request.id)
            self._issued[grant.grant_id] = grant
        return grant
