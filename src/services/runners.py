"""Offline leasing of authorized tasks to simulated personal and managed runners.

Issues no credentials, invokes no CLI, provider, shell or network, and never falls back to another runner.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from uuid import UUID

from src.domain.approval import (
    ApprovalExpired,
    ApprovalVerifier,
    Grant,
    ReviewerContext,
)
from src.domain.release import Scope


class RunnerError(ValueError):
    """The lease cannot be issued or is no longer valid."""


class UntrustedTask(RunnerError):
    """The task's grant was not issued by the trusted approval verifier."""


class UnknownRunner(RunnerError):
    """The authenticated runner identity is not registered."""


class RunnerScopeMismatch(RunnerError):
    """The runner may not serve the task's tenant, project or target."""


class NotRunnerOwner(RunnerError):
    """A personal runner serves only its authenticated owner."""


class LeaseConflict(RunnerError):
    """The task already holds an unexpired lease."""


class LeaseLost(RunnerError):
    """The lease is unknown, revoked or superseded."""


class RunnerRevoked(LeaseLost):
    """The runner device was revoked."""


class StaleFence(LeaseLost):
    """A newer lease superseded this fence."""


class LeaseExpired(LeaseLost):
    """The lease window has closed."""


class RunnerKind(str, Enum):
    PERSONAL = "personal"
    MANAGED = "managed"


@dataclass(frozen=True)
class Runner:
    """Trusted registration from authorized configuration, never from the task or the runner's claims."""
    runner_id: str
    kind: RunnerKind
    org_id: UUID
    project_id: UUID
    owner_id: str | None = None  # required for personal runners
    scopes: frozenset[Scope] = frozenset()  # managed runners serve only these exact scopes

    def __post_init__(self) -> None:
        if not self.runner_id:
            raise RunnerError("runner_id is required")
        if self.kind is RunnerKind.PERSONAL and (not self.owner_id or self.scopes):
            raise RunnerError("personal runners need an owner and no shared scopes")
        if self.kind is RunnerKind.MANAGED and (self.owner_id is not None or not self.scopes):
            raise RunnerError("managed runners need explicit scopes and no personal owner")
        if any((s.org_id, s.project_id) != (self.org_id, self.project_id) for s in self.scopes):
            raise RunnerError("managed scopes must stay inside the runner's tenant and project")


@dataclass(frozen=True)
class AuthorizedTask:
    task_id: UUID
    grant: Grant
    principal_id: str  # authenticated principal that submitted the task


@dataclass(frozen=True)
class Lease:
    job_id: UUID
    runner_id: str
    fence: int
    expires_at: datetime


@dataclass(frozen=True)
class Hold:
    task_id: UUID
    reason: str


@dataclass(frozen=True)
class _Active:
    lease: Lease
    scope: Scope
    reviewer_id: str


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise RunnerError("clock must return a UTC timestamp")
    return value


@dataclass
class RunnerLeases:
    clock: Callable[[], datetime]
    verifier: ApprovalVerifier  # trusted source of issued grants
    runners: Mapping[str, Runner]
    reviewers: Sequence[ReviewerContext]
    reviewer_capacity: Mapping[str, int]  # remaining independent reviews per reviewer
    ttl: timedelta = timedelta(minutes=5)
    _capacity: dict[str, int] = field(init=False, repr=False)
    _fences: dict[UUID, int] = field(default_factory=dict, init=False, repr=False)
    _active: dict[UUID, _Active] = field(default_factory=dict, init=False, repr=False)
    _bound: dict[UUID, UUID] = field(default_factory=dict, init=False, repr=False)  # grant_id -> task_id
    _tasks: dict[UUID, AuthorizedTask] = field(default_factory=dict, init=False, repr=False)  # task_id -> task
    _revoked: set[str] = field(default_factory=set, init=False, repr=False)
    _holds: list[Hold] = field(default_factory=list, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self.runners = dict(self.runners)
        self.reviewers = tuple(self.reviewers)
        self._capacity = dict(self.reviewer_capacity)
        self._check_ttl()

    def _check_ttl(self) -> None:
        if not isinstance(self.ttl, timedelta) or self.ttl <= timedelta(0):
            raise RunnerError("ttl must be positive")

    @property
    def holds(self) -> tuple[Hold, ...]:
        with self._lock:
            return tuple(self._holds)

    def _runner(self, runner_id: str) -> Runner:
        runner = self.runners.get(runner_id)
        if runner is None or runner.runner_id != runner_id:
            raise UnknownRunner("runner is not registered")
        if runner_id in self._revoked:
            raise RunnerRevoked("runner was revoked")
        return runner

    @staticmethod
    def _check_scope(runner: Runner, task: AuthorizedTask) -> None:
        scope = task.grant.scope
        if (scope.org_id, scope.project_id) != (runner.org_id, runner.project_id):
            raise RunnerScopeMismatch("runner belongs to another tenant or project")
        if runner.kind is RunnerKind.PERSONAL:
            if task.principal_id != runner.owner_id:
                raise NotRunnerOwner("personal runner serves only its owner")
        elif scope not in runner.scopes:
            raise RunnerScopeMismatch("managed runner is not scoped to this target")
        if task.principal_id != task.grant.actor_id:
            raise UntrustedTask("task submitter is not the grant's authorized actor")

    def _reviewer(self, task: AuthorizedTask, runner: Runner) -> str | None:
        excluded = {task.principal_id, task.grant.actor_id, task.grant.proposer_id, runner.owner_id}
        for r in self.reviewers:
            if (r.principal_id and r.principal_id not in excluded and task.grant.scope in r.reviewable
                    and self._capacity.get(r.principal_id, 0) > 0):
                return r.principal_id
        return None

    def lease(self, task: AuthorizedTask, runner_id: str) -> Lease | Hold:
        """runner_id comes from the verified runner connection, not from the task."""
        grant = task.grant
        with self._lock:
            self._check_ttl()
            now = _utc(self.clock())
            if not self.verifier.is_issued(grant):
                raise UntrustedTask("grant was not issued by the trusted verifier")
            if now >= grant.expires_at:
                raise ApprovalExpired("grant has expired")
            if self._bound.get(grant.grant_id, task.task_id) != task.task_id:
                raise UntrustedTask("grant is already bound to another task")
            if self._tasks.get(task.task_id, task) != task:
                raise UntrustedTask("task id is bound to another grant or submitter")
            runner = self._runner(runner_id)
            self._check_scope(runner, task)
            current = self._active.get(task.task_id)
            if current is not None and now < current.lease.expires_at and current.lease.runner_id not in self._revoked:
                raise LeaseConflict("task already has an active lease")
            reviewer = self._reviewer(task, runner)
            if reviewer is None:
                hold = Hold(task.task_id, "no independent reviewer available")
                self._holds.append(hold)
                return hold
            self._capacity[reviewer] -= 1
            self._bound[grant.grant_id] = task.task_id
            self._tasks[task.task_id] = task
            fence = self._fences.get(task.task_id, 0) + 1
            self._fences[task.task_id] = fence
            lease = Lease(task.task_id, runner_id, fence, min(now + self.ttl, grant.expires_at))
            self._active[task.task_id] = _Active(lease, grant.scope, reviewer)
            return lease

    def validate(self, lease: Lease, runner_id: str) -> Scope:
        """Check the lease before every executor step. Returns the requested scope it is bound to.

        runner_id comes from the verified runner connection, not from the lease.
        """
        with self._lock:
            now = _utc(self.clock())
            self._runner(runner_id)
            if lease.runner_id in self._revoked:
                raise RunnerRevoked("runner was revoked")
            current = self._active.get(lease.job_id)
            if current is None:
                raise LeaseLost("no lease for this job")
            if lease.fence != self._fences[lease.job_id] or lease.fence != current.lease.fence:
                raise StaleFence("lease fence is outdated")
            if lease != current.lease:
                raise LeaseLost("lease differs from the issued lease")
            if runner_id != current.lease.runner_id:
                raise LeaseLost("lease was issued to another runner")
            if now >= lease.expires_at:
                raise LeaseExpired("lease has expired")
            return current.scope

    def revoke(self, runner_id: str) -> None:
        with self._lock:
            self._revoked.add(runner_id)
            for job_id in [j for j, a in self._active.items() if a.lease.runner_id == runner_id]:
                del self._active[job_id]
