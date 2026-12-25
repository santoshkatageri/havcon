"""Offline delegation of one granted operation to a pinned workflow through a typed operations adapter.

Verifies the trusted Grant before any dispatch, keys every submission by a stable idempotency key,
and reconciles a lost acknowledgement by lookup before any retry. Unknown outcomes fail closed.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from uuid import UUID

from src.adapters.operations import (
    AckLost,
    JobSpec,
    OperationsAdapter,
    OperationsError,
    PinnedWorkflows,
    UntrustedWrapper,
    WorkflowRef,
)
from src.domain.approval import ApprovalExpired, ApprovalVerifier, Grant, subject_digest
from src.domain.release import sha256_digest


class DelegationError(ValueError):
    """The operation cannot be delegated."""


class UntrustedGrant(DelegationError):
    """The grant was not issued by the trusted verifier, or the request does not match it."""


class PlanMismatch(DelegationError):
    """The saved plan bytes differ from the approved plan digest."""


class OutcomeUnknown(RuntimeError):
    """The executor outcome is uncertain. Reconcile; never resubmit blindly."""


@dataclass(frozen=True)
class DelegationRequest:
    request_id: UUID
    grant: Grant
    workflow: WorkflowRef
    principal_id: str  # from verified authentication


@dataclass(frozen=True)
class Delegated:
    request_id: UUID
    idempotency_key: str
    run_id: str


class _State(Enum):
    UNCERTAIN = "uncertain"
    DONE = "done"


def idempotency_key(request: DelegationRequest) -> str:
    """Stable per approved operation: verified grant/request identity, scope, revision and action only.

    Deliberately excludes the workflow reference, so changing pinned configuration cannot mint a fresh
    key (and thus a second job) for a grant that was already used.
    """
    g = request.grant
    return sha256_digest(json.dumps({
        "request_id": str(g.request_id), "grant_id": str(g.grant_id),
        "subject": subject_digest(g.scope, g.revision), "action": g.action, "actor_id": g.actor_id,
    }, sort_keys=True).encode())


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise DelegationError("clock must return a UTC timestamp")
    return value


@dataclass
class Delegator:
    clock: Callable[[], datetime]
    verifier: ApprovalVerifier  # trusted issuer of grants
    workflows: PinnedWorkflows  # authorized configuration, never from the request
    adapter: OperationsAdapter
    _bound: dict[UUID, UUID] = field(default_factory=dict, init=False, repr=False)  # grant_id -> request_id
    _state: dict[str, tuple[_State, JobSpec, str | None]] = field(default_factory=dict, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def delegate(self, request: DelegationRequest, plan_bytes: bytes) -> Delegated:
        # Serialises this instance only; cross-instance atomicity is the adapter's idempotent submit.
        with self._lock:
            spec = self._authorize(request, plan_bytes)
            key = spec.idempotency_key
            state, cached, run_id = self._state.get(key, (None, None, None))
            if cached is not None and cached != spec:
                raise OutcomeUnknown("key is held by a different job spec; refusing to dispatch")
            if state is _State.DONE and run_id is not None:
                return Delegated(request.request_id, key, run_id)
            if state is None and _utc(self.clock()) >= request.grant.expires_at:
                raise ApprovalExpired("grant has expired; no dispatch")
            self._bound[request.grant.grant_id] = request.request_id
            # Local state may be missing (restart): only a trustworthy negative lookup permits submit.
            found = self._reconcile(spec)
            if found is not None:
                return found
            if _utc(self.clock()) >= request.grant.expires_at:
                raise ApprovalExpired("grant has expired; no dispatch")
            self._state[key] = (_State.UNCERTAIN, spec, None)  # held until the executor confirms
            try:
                run_id = self.adapter.submit(spec)
            except AckLost:
                found = self._reconcile(spec)
                if found is None:
                    raise OutcomeUnknown("acknowledgement lost and job not yet visible") from None
                return found
            except OperationsError as exc:
                raise OutcomeUnknown("executor did not confirm submission") from exc
            self._state[key] = (_State.DONE, spec, run_id)
            return Delegated(request.request_id, key, run_id)

    def _authorize(self, request: DelegationRequest, plan_bytes: bytes) -> JobSpec:
        grant = request.grant
        if not self.verifier.is_issued(grant):
            raise UntrustedGrant("grant was not issued by the trusted verifier")
        if not request.principal_id or request.principal_id != grant.actor_id:
            raise UntrustedGrant("caller is not the grant's authorized actor")
        if request.request_id != grant.request_id:
            raise UntrustedGrant("delegation request is not the approved request")
        if self._bound.get(grant.grant_id, request.request_id) != request.request_id:
            raise UntrustedGrant("grant is already bound to another delegation")
        if not isinstance(plan_bytes, bytes) or sha256_digest(plan_bytes) != grant.revision.plan_digest:
            raise PlanMismatch("saved plan bytes do not match the approved plan digest")
        workflow = self.workflows.resolve(grant.scope, grant.action, request.workflow)
        if workflow.commit_sha != grant.revision.ops_sha:  # pipelines live in the approved ops revision
            raise UntrustedWrapper("pinned workflow commit is not the approved ops revision")
        return JobSpec(idempotency_key(request), workflow, grant.scope, grant.revision, grant.action,
                       grant.grant_id)

    def _reconcile(self, spec: JobSpec) -> Delegated | None:
        """Look up by idempotency key. None means the executor confirms no job exists."""
        try:
            job = self.adapter.lookup(spec.idempotency_key)
        except OperationsError as exc:
            raise OutcomeUnknown("lookup failed; refusing to resubmit") from exc
        if job is None:
            return None
        if job.spec != spec:
            raise OutcomeUnknown("executor job under this key does not match the authorized spec")
        self._state[spec.idempotency_key] = (_State.DONE, spec, job.run_id)
        return Delegated(self._bound[spec.grant_id], spec.idempotency_key, job.run_id)
