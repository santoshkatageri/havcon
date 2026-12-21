"""Deterministic release decision: correlate one attempt's evidence and explain every hold.

REVIEW_READY only hands the release to a human reviewer. Nothing here approves or dispatches.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from uuid import UUID

from src.domain.release import InMemoryEvidenceStore, InvalidEvidence, Observation, Revision, Scope, sha256_digest

ACCESS, CHANGE, JOURNEY = "access", "revision_change", "user_journey"
REQUIRED = (ACCESS, CHANGE, JOURNEY)
PASSING = {ACCESS: "pass", CHANGE: "changed", JOURNEY: "pass"}
DEFAULT_MAX_AGE = timedelta(minutes=15)
DEFAULT_MAX_SKEW = timedelta(seconds=30)
_eid = InMemoryEvidenceStore.evidence_id


class DecisionState(str, Enum):
    HOLD = "HOLD"
    REVIEW_READY = "REVIEW_READY"  # ready for a human reviewer; never an approval


@dataclass(frozen=True)
class Decision:
    state: DecisionState
    reasons: tuple[str, ...]
    evidence_ids: tuple[UUID, ...]
    policy_digest: str
    expires_at: datetime


def _attempt(e: Observation) -> str:
    return f"{e.source}/{e.run_id}#{e.attempt}"


def evaluate(scope: Scope, revision: Revision, events: Sequence[Observation], now: datetime, *,
             expected_identity: str, max_age: timedelta = DEFAULT_MAX_AGE,
             max_skew: timedelta = DEFAULT_MAX_SKEW) -> Decision:
    """Fixed gates over one source/run. Input order never changes the result."""
    if not isinstance(now, datetime) or now.utcoffset() != timedelta(0):
        raise InvalidEvidence("now must be a UTC timestamp")
    if not isinstance(expected_identity, str) or not expected_identity or expected_identity != expected_identity.strip():
        raise InvalidEvidence("expected_identity must be a non-empty string")
    if max_age <= timedelta(0) or max_skew < timedelta(0):
        raise InvalidEvidence("max_age must be positive and max_skew non-negative")
    policy = sha256_digest(json.dumps({
        "required": PASSING, "identity": expected_identity,
        "max_age_s": max_age.total_seconds(), "max_skew_s": max_skew.total_seconds(),
    }, sort_keys=True).encode())

    holds: set[str] = set()
    notes: set[str] = set()
    cited: set[UUID] = set()

    def hold(reason: str, *evs: Observation) -> None:
        holds.add(reason)
        cited.update(_eid(e) for e in evs)

    unique: dict[UUID, Observation] = {}
    for e in events:
        if not isinstance(e, Observation):
            raise InvalidEvidence("events must be Observation instances")
        key = _eid(e)
        if key in unique and unique[key] != e:
            hold(f"conflict: event {key} has differing payloads", e)
        unique.setdefault(key, e)

    scoped = [e for e in unique.values() if e.scope == scope]
    if len(scoped) < len(unique):
        notes.add(f"ignored {len(unique) - len(scoped)} event(s) outside the expected scope")

    revisions: dict[str, set[Revision]] = {}
    for e in scoped:
        revisions.setdefault(_attempt(e), set()).add(e.revision)
    for name, revs in revisions.items():
        if len(revs) > 1:
            hold(f"conflict: attempt {name} reports {len(revs)} revisions", *[e for e in scoped if _attempt(e) == name])

    current = [e for e in scoped if e.revision == revision]
    if len(current) < len(scoped):
        notes.add(f"ignored {len(scoped) - len(current)} event(s) for a different revision")

    fresh: list[Observation] = []
    for e in current:
        if e.observed_at > now + max_skew:
            hold(f"future: {e.signal} event {_eid(e)} is after the evaluation clock", e)
        elif e.observed_at < now - max_age:
            notes.add(f"stale: ignored {e.signal} event {_eid(e)}")
        elif e.identity_id != expected_identity:
            hold(f"identity mismatch: {e.signal} event {_eid(e)} asserted by {e.identity_id!r}", e)
        else:
            fresh.append(e)

    selected: list[Observation] = []
    runs = {(e.source, e.run_id) for e in fresh}
    if len(runs) > 1:
        hold(f"ambiguous: evidence spans {len(runs)} source/run pairs; attempts are not stitched", *fresh)
    elif runs:
        latest = max(e.attempt for e in fresh)
        selected = [e for e in fresh if e.attempt == latest]
        older = [e for e in fresh if e.attempt < latest]
        if older and min(e.observed_at for e in selected) <= max(e.observed_at for e in older):
            hold(f"ambiguous: attempt {latest} does not strictly follow earlier attempts", *selected, *older)
        elif older:
            notes.add(f"attempt {latest} supersedes attempts {sorted({e.attempt for e in older})}")

    for e in selected:
        if e.signal not in PASSING:
            hold(f"unknown signal {e.signal!r} in event {_eid(e)}", e)
    for signal in REQUIRED:
        evs = [e for e in selected if e.signal == signal]
        results = sorted({e.result for e in evs})
        if not evs:
            hold(f"missing: no fresh {signal} evidence from {expected_identity!r} for this revision and scope")
        elif len(results) > 1:
            hold(f"conflict: {signal} reports {results}", *evs)
        elif results == ["no_change"]:
            hold("no-change: deployment reported no revision change for a changed rollout", *evs)
        elif results != [PASSING[signal]]:
            hold(f"failed: {signal} result {results[0]!r}", *evs)

    used = {_eid(e) for e in selected}
    if holds:
        return Decision(DecisionState.HOLD, tuple(sorted(holds)) + tuple(sorted(notes)),
                        tuple(sorted(cited | used, key=str)), policy, now)
    return Decision(DecisionState.REVIEW_READY, ("ready for human review; not an approval",) + tuple(sorted(notes)),
                    tuple(sorted(used, key=str)), policy, min(e.observed_at for e in selected) + max_age)
