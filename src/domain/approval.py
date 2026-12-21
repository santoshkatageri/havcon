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
    state: str
    reasons: Sequence[str]
    evidence_ids: Sequence[UUID]
    policy_digest: str
    expires_at: datetime


def decision_digest(decision: DecisionLike) -> str:
    return sha256_digest(json.dumps({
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


_BOUND = ("scope", "revision", "action", "actor_id", "decision_digest", "policy_digest")


@dataclass
class ApprovalVerifier:
    clock: Callable[[], datetime]
    _consumed: set[UUID] = field(default_factory=set, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def verify(self, request: ApprovalRequest, approval: Approval, plan_bytes: bytes,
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
        with self._lock:
            if request.id in self._consumed:
                raise ApprovalReplayed("request already consumed")
            self._consumed.add(request.id)
        return Grant(uuid5(_GRANT_NAMESPACE, f"{request.id}:{reviewer.principal_id}"), request.id,
                     request.scope, request.revision, request.action, request.actor_id,
                     reviewer.principal_id, expires_at)
