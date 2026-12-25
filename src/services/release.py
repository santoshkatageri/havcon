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
    scope: Scope  # subject the decision was evaluated for
    revision: Revision
    # Accepted evidence behind "failed:" holds; empty when none or when conflicts/ambiguity make attribution inconclusive.
    failed_evidence_ids: tuple[UUID, ...] = ()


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
    failed: set[UUID] = set()
    inconclusive = False  # any conflict, ambiguity or supersession: failures are not uniquely attributable

    def hold(reason: str, *evs: Observation, unclear: bool = False) -> None:
        nonlocal inconclusive
        holds.add(reason)
        cited.update(_eid(e) for e in evs)
        inconclusive = inconclusive or unclear

    # Foreign scope is dropped first: it never reaches dedupe, conflicts or citations.
    scoped: list[Observation] = []
    for e in events:
        if not isinstance(e, Observation):
            raise InvalidEvidence("events must be Observation instances")
        if e.scope == scope:
            scoped.append(e)
    if len(scoped) < len(events):
        notes.add(f"ignored {len(events) - len(scoped)} event(s) outside the expected scope")

    # Differing payloads under one key: exclude every variant, cite only the key (order-free).
    variants: dict[UUID, set[Observation]] = {}
    for e in scoped:
        variants.setdefault(_eid(e), set()).add(e)
    unique: list[Observation] = []
    for key, vs in variants.items():
        if len(vs) > 1:
            hold(f"conflict: event {key} has {len(vs)} differing payloads; all excluded", unclear=True)
            cited.add(key)
        else:
            unique.extend(vs)

    revisions: dict[str, set[Revision]] = {}
    for e in unique:
        revisions.setdefault(_attempt(e), set()).add(e.revision)
    for name, revs in revisions.items():
        if len(revs) > 1:
            hold(f"conflict: attempt {name} reports {len(revs)} revisions", *[e for e in unique if _attempt(e) == name],
                 unclear=True)

    # A source/run is relevant if it has any non-stale event for this revision.
    floor = now - max_age
    by_run: dict[tuple[str, str], list[Observation]] = {}
    for e in unique:
        by_run.setdefault((e.source, e.run_id), []).append(e)
    relevant = {k: v for k, v in by_run.items() if any(e.revision == revision and e.observed_at > floor for e in v)}
    skipped = len(unique) - sum(len(v) for v in relevant.values())
    if skipped:
        notes.add(f"ignored {skipped} event(s) from source/run pairs without fresh evidence for this revision")

    # Latest attempt is chosen before freshness, revision or identity filters, so a stale or
    # retargeted retry can never hand the decision back to an older success.
    selected: list[Observation] = []
    if len(relevant) > 1:
        hold(f"ambiguous: evidence spans {len(relevant)} source/run pairs; attempts are not stitched",
             *[e for v in relevant.values() for e in v], unclear=True)
    elif relevant:
        (run_events,) = relevant.values()
        latest = max(e.attempt for e in run_events)
        selected = [e for e in run_events if e.attempt == latest]
        older = [e for e in run_events if e.attempt < latest]
        if older and min(e.observed_at for e in selected) <= max(e.observed_at for e in older):
            hold(f"ambiguous: attempt {latest} does not strictly follow earlier attempts", *selected, *older, unclear=True)
        elif older:
            notes.add(f"attempt {latest} supersedes attempts {sorted({e.attempt for e in older})}")

    current: list[Observation] = []
    for e in selected:
        if e.revision != revision:
            hold(f"superseded: latest attempt {e.attempt} targets a different revision", e, unclear=True)
        elif e.observed_at > now + max_skew:
            hold(f"future: {e.signal} event {_eid(e)} is after the evaluation clock", e)
        elif e.observed_at <= floor:  # strict: REVIEW_READY expiry is always after now
            notes.add(f"stale: ignored {e.signal} event {_eid(e)}")
        elif e.identity_id != expected_identity:
            hold(f"identity mismatch: {e.signal} event {_eid(e)} asserted by {e.identity_id!r}", e)
        else:
            current.append(e)
    selected = current

    for e in selected:
        if e.signal not in PASSING:
            hold(f"unknown signal {e.signal!r} in event {_eid(e)}", e)
    for signal in REQUIRED:
        evs = [e for e in selected if e.signal == signal]
        results = sorted({e.result for e in evs})
        if not evs:
            hold(f"missing: no fresh {signal} evidence from {expected_identity!r} for this revision and scope")
        elif len(results) > 1:
            hold(f"conflict: {signal} reports {results}", *evs, unclear=True)
        elif results == ["no_change"]:
            hold("no-change: deployment reported no revision change for a changed rollout", *evs)
        elif results != [PASSING[signal]]:
            hold(f"failed: {signal} result {results[0]!r}", *evs)
            failed.update(_eid(e) for e in evs)

    used = {_eid(e) for e in selected}
    if holds:
        return Decision(DecisionState.HOLD, tuple(sorted(holds)) + tuple(sorted(notes)),
                        tuple(sorted(cited | used, key=str)), policy, now, scope, revision,
                        () if inconclusive else tuple(sorted(failed, key=str)))
    return Decision(DecisionState.REVIEW_READY, ("ready for human review; not an approval",) + tuple(sorted(notes)),
                    tuple(sorted(used, key=str)), policy, min(e.observed_at for e in selected) + max_age,
                    scope, revision)
