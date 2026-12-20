"""Immutable release evidence: typed models, signed event verification and an in-memory store."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

SCHEMA_VERSION = 1
SIGNATURE_HEADER = "x-havcon-signature"
DIGEST_HEADER = "x-havcon-payload-digest"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # canonical form only
_ID_NAMESPACE = UUID("6f1c2a52-8d0e-5b7a-9c3e-4a1d2f6b8e90")

# Returns the authenticated source for a valid signature over the exact bytes, else None.
VerifySignature = Callable[[bytes, str], str | None]


class InvalidEvidence(ValueError):
    """The event failed verification and must not be stored."""


class ScopeMismatch(InvalidEvidence):
    """The authenticated source is not authorized for the scope named in the event."""


class EvidenceConflict(InvalidEvidence):
    """A different payload reuses an accepted identity. It was quarantined, not stored."""
    def __init__(self, message: str, existing_id: UUID) -> None:
        super().__init__(message)
        self.existing_id = existing_id


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _text(value: Any, name: str, pattern: re.Pattern[str] | None = None) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or (pattern and not pattern.fullmatch(value)):
        raise InvalidEvidence(f"{name} must be a well-formed non-empty string")
    return value


@dataclass(frozen=True)
class Scope:
    org_id: UUID
    project_id: UUID
    environment: str
    target_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.org_id, UUID) or not isinstance(self.project_id, UUID):
            raise InvalidEvidence("scope ids must be UUIDs")
        _text(self.environment, "environment")
        _text(self.target_id, "target_id")


@dataclass(frozen=True)
class Revision:
    source_sha: str
    ops_sha: str
    artifact_digest: str
    plan_digest: str

    def __post_init__(self) -> None:
        for name in ("source_sha", "ops_sha", "artifact_digest", "plan_digest"):
            _text(getattr(self, name), name, _DIGEST if name.endswith("digest") else _SHA)


@dataclass(frozen=True)
class Observation:
    source: str
    run_id: str
    attempt: int
    event_id: str
    scope: Scope
    revision: Revision
    observed_at: datetime
    identity_id: str
    signal: str
    result: str
    evidence_digest: str  # digest of the referenced evidence artifact, asserted inside the payload
    payload_digest: str  # digest of the exact signed bytes that carried this observation

    def __post_init__(self) -> None:
        for name in ("source", "run_id", "event_id", "identity_id", "signal", "result"):
            _text(getattr(self, name), name)
        if type(self.attempt) is not int or self.attempt < 1:
            raise InvalidEvidence("attempt must be a positive integer")
        if not isinstance(self.scope, Scope) or not isinstance(self.revision, Revision):
            raise InvalidEvidence("scope and revision must be typed")
        if not isinstance(self.observed_at, datetime) or self.observed_at.utcoffset() != timedelta(0):
            raise InvalidEvidence("observed_at must be a UTC timestamp")
        for name in ("evidence_digest", "payload_digest"):
            _text(getattr(self, name), name, _DIGEST)
        if self.evidence_digest == self.payload_digest:
            raise InvalidEvidence("evidence_digest must reference evidence, not the event payload")


_EVENT_FIELDS = frozenset({"schema_version", "source", "run_id", "attempt", "event_id", "scope", "revision",
                           "observed_at", "identity_id", "signal", "result", "evidence_digest"})


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise InvalidEvidence("duplicate key in payload")
    return dict(pairs)


def _object(value: Any, fields: frozenset[str], name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise InvalidEvidence(f"{name} does not match schema version {SCHEMA_VERSION}")
    return value


def _parse(raw: bytes, payload_digest: str) -> Observation:
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidEvidence("payload is not UTF-8 JSON") from exc
    body = _object(body, _EVENT_FIELDS, "event")
    if type(body["schema_version"]) is not int or body["schema_version"] != SCHEMA_VERSION:
        raise InvalidEvidence("unsupported schema_version")
    scope = _object(body["scope"], frozenset(f.name for f in fields(Scope)), "scope")
    revision = _object(body["revision"], frozenset(f.name for f in fields(Revision)), "revision")
    try:
        observed_at = datetime.fromisoformat(_text(body["observed_at"], "observed_at"))
    except ValueError as exc:
        raise InvalidEvidence("observed_at must be ISO 8601") from exc
    return Observation(
        source=body["source"], run_id=body["run_id"], attempt=body["attempt"], event_id=body["event_id"],
        scope=Scope(UUID(_text(scope["org_id"], "org_id", _UUID)),
                    UUID(_text(scope["project_id"], "project_id", _UUID)), scope["environment"], scope["target_id"]),
        revision=Revision(**revision), observed_at=observed_at, identity_id=body["identity_id"],
        signal=body["signal"], result=body["result"], evidence_digest=body["evidence_digest"],
        payload_digest=payload_digest,
    )


@dataclass(frozen=True)
class EvidenceVerifier:
    """Verify signed events with injected signer verification, authorized scopes and clock."""
    verify_signature: VerifySignature
    authorized_scopes: Mapping[str, frozenset[Scope]]
    clock: Callable[[], datetime]
    max_age: timedelta = timedelta(minutes=5)
    max_skew: timedelta = timedelta(seconds=30)

    def verify_event(self, raw: bytes, headers: Mapping[str, str]) -> Observation:
        lowered = {key.lower(): value for key, value in headers.items()}
        digest = sha256_digest(raw)
        if not hmac.compare_digest(lowered.get(DIGEST_HEADER, "").encode(), digest.encode()):
            raise InvalidEvidence("payload digest does not match the body")
        signature = lowered.get(SIGNATURE_HEADER, "")
        try:
            source = self.verify_signature(raw, signature) if signature else None
        except Exception as exc:  # fail closed on any verifier error
            raise InvalidEvidence("signature verification failed") from exc
        if not isinstance(source, str) or not source:
            raise InvalidEvidence("signature verification failed")
        observation = _parse(raw, digest)
        if observation.source != source:
            raise InvalidEvidence("event source does not match the authenticated signer")
        if observation.scope not in self.authorized_scopes.get(source, frozenset()):
            raise ScopeMismatch("source is not authorized for the event scope")
        now = self.clock()
        if observation.observed_at < now - self.max_age:
            raise InvalidEvidence("observation is outside the replay window")
        if observation.observed_at > now + self.max_skew:
            raise InvalidEvidence("observation is in the future")
        return observation


@dataclass(frozen=True)
class Quarantined:
    observation: Observation
    reason: str
    existing_id: UUID


class InMemoryEvidenceStore:
    """Accept each event key once. Exact replays are no-ops; conflicts are quarantined."""

    def __init__(self) -> None:
        self._accepted: dict[UUID, Observation] = {}
        self._attempts: dict[tuple[Scope, str, str, int], UUID] = {}
        self._quarantine: list[Quarantined] = []

    @staticmethod
    def evidence_id(event: Observation) -> UUID:
        s = event.scope
        key = [str(s.org_id), str(s.project_id), s.environment, s.target_id, event.source, event.event_id]
        return uuid5(_ID_NAMESPACE, json.dumps(key))

    def ingest(self, event: Observation) -> UUID:
        if not isinstance(event, Observation):
            raise InvalidEvidence("only verified observations can be ingested")
        evidence_id = self.evidence_id(event)
        prior = self._accepted.get(evidence_id)
        if prior is not None:
            if prior == event:
                return evidence_id
            self._reject(event, evidence_id, "payload differs for an accepted event key")
        attempt_key = (event.scope, event.source, event.run_id, event.attempt)
        bound = self._attempts.get(attempt_key)
        if bound is not None and self._accepted[bound].revision != event.revision:
            self._reject(event, bound, "attempt is already bound to a different revision")
        self._accepted[evidence_id] = event
        self._attempts.setdefault(attempt_key, evidence_id)
        return evidence_id

    def _reject(self, event: Observation, existing_id: UUID, reason: str) -> None:
        self._quarantine.append(Quarantined(event, reason, existing_id))
        raise EvidenceConflict(reason, existing_id)

    @property
    def accepted(self) -> tuple[Observation, ...]:
        return tuple(self._accepted.values())

    @property
    def quarantined(self) -> tuple[Quarantined, ...]:
        return tuple(self._quarantine)
