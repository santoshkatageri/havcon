"""Typed operations adapter: pinned workflow allowlist and an in-memory fake executor.

No provider, CLI, shell, subprocess, network or credential. The fake is the only executor.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol
from uuid import UUID, uuid5

from src.domain.release import Revision, Scope

_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"[a-z0-9][a-z0-9._/-]{0,127}")
_JOB_NAMESPACE = UUID("4d1c9e7a-3b52-5f08-9a6e-1e2d3c4b5a69")


class OperationsError(RuntimeError):
    """The executor did not confirm the outcome."""


class AckLost(OperationsError):
    """Submission may have been accepted, but no acknowledgement arrived."""


class ExecutorUnavailable(OperationsError):
    """The executor could not be reached; the outcome of the call is unknown."""


class UntrustedWrapper(ValueError):
    """The workflow reference is not on the authorized pinned allowlist."""


@dataclass(frozen=True)
class WorkflowRef:
    """Immutable automation reference: wrapper and workflow pinned to a full commit SHA."""
    wrapper: str
    workflow_id: str
    commit_sha: str

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.wrapper) or not _NAME.fullmatch(self.workflow_id):
            raise UntrustedWrapper("wrapper and workflow_id must be plain names")
        if not _SHA.fullmatch(self.commit_sha):
            raise UntrustedWrapper("workflow must be pinned to a full lowercase commit SHA")


@dataclass(frozen=True)
class JobSpec:
    idempotency_key: str
    workflow: WorkflowRef
    scope: Scope
    revision: Revision
    action: str
    grant_id: UUID


@dataclass(frozen=True)
class ExternalJob:
    run_id: str
    spec: JobSpec


@dataclass(frozen=True)
class PinnedWorkflows:
    """Authorized configuration: (scope, action) -> the only workflow allowed to run it."""
    allowed: Mapping[tuple[Scope, str], WorkflowRef]

    def __post_init__(self) -> None:  # snapshot: later caller mutation cannot change approved resolution
        object.__setattr__(self, "allowed", MappingProxyType(dict(self.allowed)))

    def resolve(self, scope: Scope, action: str, requested: WorkflowRef) -> WorkflowRef:
        pinned = self.allowed.get((scope, action))
        if pinned is None or not isinstance(requested, WorkflowRef) or requested != pinned:
            raise UntrustedWrapper("workflow is not the pinned reference for this scope and action")
        return pinned


class OperationsAdapter(Protocol):
    def submit(self, spec: JobSpec) -> str: ...
    def lookup(self, idempotency_key: str) -> ExternalJob | None: ...


@dataclass
class FakeOperationsAdapter:
    """Deliberately non-deduplicating: every accepted submit creates a new job, so duplicates are visible."""
    drop_ack: int = 0  # next N accepted submits lose their acknowledgement
    fail_submit: int = 0  # next N submits fail before acceptance
    fail_lookup: int = 0  # next N lookups fail
    jobs: list[ExternalJob] = field(default_factory=list)
    submit_calls: int = 0
    lookup_calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def submit(self, spec: JobSpec) -> str:
        with self._lock:
            self.submit_calls += 1
            if self.fail_submit:
                self.fail_submit -= 1
                raise ExecutorUnavailable("executor unreachable")
            job = ExternalJob(f"run-{uuid5(_JOB_NAMESPACE, f'{spec.idempotency_key}:{len(self.jobs)}')}", spec)
            self.jobs.append(job)
            if self.drop_ack:
                self.drop_ack -= 1
                raise AckLost("acknowledgement lost")
            return job.run_id

    def lookup(self, idempotency_key: str) -> ExternalJob | None:
        with self._lock:
            self.lookup_calls += 1
            if self.fail_lookup:
                self.fail_lookup -= 1
                raise ExecutorUnavailable("lookup unavailable")
            matches = [j for j in self.jobs if j.spec.idempotency_key == idempotency_key]
            return matches[0] if matches else None
