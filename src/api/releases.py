"""Read-only release timeline API. Offline: principal, release source and clock are injected.

Tenant, project and repository access come only from the trusted principal, never from the request.
Anything outside that scope is indistinguishable from a release that does not exist.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException

from src.domain.release import InMemoryEvidenceStore, Observation, Revision, Scope
from src.services.release import PASSING, Decision, DecisionState, evaluate

NOT_FOUND = "release not found"
_eid = InMemoryEvidenceStore.evidence_id


@dataclass(frozen=True)
class Principal:
    """Verified caller context. In this slice it is simulated and injected by the app factory."""
    principal_id: str
    org_id: UUID
    repositories: Mapping[UUID, frozenset[str]]  # project_id -> repositories the caller may read


@dataclass(frozen=True)
class ReleaseRecord:
    release_id: str
    scope: Scope
    repository: str
    revision: Revision
    expected_identity: str
    events: tuple[Observation, ...] = field(default_factory=tuple)


class ReleaseSource(Protocol):
    def get(self, org_id: UUID, project_id: UUID, release_id: str) -> ReleaseRecord | None: ...


class InMemoryReleaseSource:
    """Fake read-only source keyed by tenant, project and release ID."""

    def __init__(self, records: Sequence[ReleaseRecord]) -> None:
        self._records: dict[tuple[UUID, UUID, str], ReleaseRecord] = {}
        for r in records:
            key = (r.scope.org_id, r.scope.project_id, r.release_id)
            if key in self._records:
                raise ValueError(f"duplicate release {key}")
            self._records[key] = r

    def get(self, org_id: UUID, project_id: UUID, release_id: str) -> ReleaseRecord | None:
        return self._records.get((org_id, project_id, release_id))


def _failed(e: Observation) -> bool:
    return PASSING.get(e.signal) != e.result


def _event_key(e: Observation) -> tuple[Any, ...]:
    # Every serialized field breaks ties, so conflicting variants of one evidence ID order deterministically.
    return (e.observed_at, e.signal, str(_eid(e)), e.result, e.identity_id, e.observed_at.isoformat())


def _event(e: Observation) -> dict[str, Any]:
    return {"evidence_id": str(_eid(e)), "signal": e.signal, "result": e.result,
            "observed_at": e.observed_at.isoformat(), "identity_id": e.identity_id, "failed": _failed(e)}


_UNATTRIBUTABLE = ("ambiguous:", "conflict:", "superseded:")  # evaluator holds that make any failure unexplainable


def _failed_step(d: Decision, events: Sequence[Observation], revision: Revision) -> dict[str, Any] | None:
    """The one event behind the evaluator's own 'failed:' hold, or None if not uniquely attributable."""
    if d.state is not DecisionState.HOLD or any(r.startswith(_UNATTRIBUTABLE) for r in d.reasons):
        return None
    cited = set(d.evidence_ids)
    hits = [e for e in events if _eid(e) in cited and e.revision == revision
            and f"failed: {e.signal} result {e.result!r}" in d.reasons]
    if len(hits) != 1:
        return None
    (e,) = hits
    return {"source": e.source, "run_id": e.run_id, "attempt": e.attempt, **_event(e)}


def build_timeline(record: ReleaseRecord, now: datetime) -> dict[str, Any]:
    events = tuple(e for e in record.events if e.scope == record.scope)  # never serialize other-scope evidence
    attempts: dict[tuple[str, str, int], list[Observation]] = {}
    for e in events:
        attempts.setdefault((e.source, e.run_id, e.attempt), []).append(e)
    ordered = sorted(attempts.items(), key=lambda kv: (min(e.observed_at for e in kv[1]), kv[0]))

    d = evaluate(record.scope, record.revision, events, now, expected_identity=record.expected_identity)
    failed_step = _failed_step(d, events, record.revision)
    rev = record.revision
    return {
        "release_id": record.release_id,
        "project_id": str(record.scope.project_id),
        "repository": record.repository,
        "environment": record.scope.environment,
        "target_id": record.scope.target_id,
        "revision": {"source_sha": rev.source_sha, "ops_sha": rev.ops_sha,
                     "artifact_digest": rev.artifact_digest, "plan_digest": rev.plan_digest},
        "decision": {"state": d.state.value, "reasons": list(d.reasons),
                     "evidence_ids": [str(i) for i in d.evidence_ids], "policy_digest": d.policy_digest,
                     "expires_at": d.expires_at.isoformat()},
        "failed_step": failed_step,
        "attempts": [{"source": s, "run_id": r, "attempt": a, "revision_matches": all(e.revision == rev for e in evs),
                      "events": [_event(e) for e in sorted(evs, key=_event_key)]}
                     for (s, r, a), evs in ordered],
    }


def create_app(source: ReleaseSource, principal: Callable[[], Principal], clock: Callable[[], datetime]) -> FastAPI:
    """App factory. Only GET is routed; there is no write, approval or dispatch endpoint."""
    app = FastAPI(title="Havcon release timeline", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/projects/{project_id}/releases/{release_id}/timeline")
    def timeline(project_id: UUID, release_id: str, caller: Principal = Depends(principal)) -> dict[str, Any]:
        repos = caller.repositories.get(project_id)
        record = source.get(caller.org_id, project_id, release_id) if repos else None
        if (record is None or not repos or record.repository not in repos
                or record.scope.org_id != caller.org_id or record.scope.project_id != project_id):
            raise HTTPException(status_code=404, detail=NOT_FOUND)
        return build_timeline(record, clock())

    return app
