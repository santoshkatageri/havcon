from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row

from src.config import settings

logger = logging.getLogger(__name__)


class AuditStore(Protocol):
    def log_audit_event(self, thread_id: str, actor: str, action_type: str, payload: dict[str, Any]) -> str: ...


class ProposalQueue(Protocol):
    def enqueue_remediation_proposal(self, proposal: dict[str, Any]) -> int: ...

    def claim_proposal(self, msg_id: int) -> dict[str, Any] | None:
        """Atomically take a proposal by id (hidden from other claimers) without deleting it."""
        ...

    def release_proposal(self, msg_id: int) -> None:
        """Give back a claimed proposal, e.g. because the PR could not be created."""
        ...

    def archive_proposal(self, msg_id: int) -> None: ...

    def read_and_archive_proposal(self, msg_id: int) -> dict[str, Any] | None: ...


class StoreBackend(AuditStore, ProposalQueue, Protocol):
    def list_audit_events(self) -> list[dict[str, Any]]: ...

    def count_recent_audit(self, action_type: str, namespace: str, workload: str, within_seconds: int, reason: str | None = None) -> int:
        """Audit rows of ``action_type`` for a workload newer than ``within_seconds``.
        Rows carry ``namespace``/``deployment_name`` (and optionally ``reason``) in their payload."""
        ...


class StoreUnavailable(RuntimeError):
    """HAVCON_STORE=postgres and the database cannot be reached."""


class PostgresStore(StoreBackend):
    def __init__(self, database_url: str):
        self.database_url = database_url

    def _conn(self):
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def ping(self):
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()

    def log_audit_event(self, thread_id: str, actor: str, action_type: str, payload: dict[str, Any]) -> str:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_logs (thread_id, actor, action_type, payload)
                    VALUES (%s, %s, %s, %s::jsonb)
                    RETURNING id::text;
                    """,
                    (thread_id, actor, action_type, json.dumps(payload)),
                )
                row = cur.fetchone()
                conn.commit()
                return row["id"]

    def enqueue_remediation_proposal(self, proposal: dict[str, Any]) -> int:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pgmq.send('remediation_approvals', %s::jsonb) AS msg_id;",
                    (json.dumps(proposal),),
                )
                row = cur.fetchone()
                conn.commit()
                return row["msg_id"]

    # pgmq has no "get by id" call, so these address the queue table directly
    # (pgmq.q_<queue>), which is its documented storage layout.
    def claim_proposal(self, msg_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE pgmq.q_remediation_approvals
                       SET vt = clock_timestamp() + interval '120 seconds', read_ct = read_ct + 1
                     WHERE msg_id = %s AND vt <= clock_timestamp()
                 RETURNING message;
                    """,
                    (msg_id,),
                )
                row = cur.fetchone()
                conn.commit()
                return row["message"] if row else None

    def release_proposal(self, msg_id: int) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE pgmq.q_remediation_approvals SET vt = clock_timestamp() WHERE msg_id = %s;", (msg_id,))
                conn.commit()

    def archive_proposal(self, msg_id: int) -> None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pgmq.archive('remediation_approvals', %s::bigint);", (msg_id,))
                conn.commit()

    def read_and_archive_proposal(self, msg_id: int) -> dict[str, Any] | None:
        message = self.claim_proposal(msg_id)
        if message is not None:
            self.archive_proposal(msg_id)
        return message

    def count_recent_audit(self, action_type: str, namespace: str, workload: str, within_seconds: int, reason: str | None = None) -> int:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT count(*) AS n FROM audit_logs
                     WHERE action_type = %s
                       AND payload->>'namespace' = %s
                       AND payload->>'deployment_name' = %s
                       AND (%s::text IS NULL OR payload->>'reason' = %s)
                       AND created_at > now() - make_interval(secs => %s);
                    """,
                    (action_type, namespace, workload, reason, reason, within_seconds),
                )
                return int(cur.fetchone()["n"])

    def list_audit_events(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id::text, thread_id, actor, action_type, payload FROM audit_logs ORDER BY created_at ASC;")
                return list(cur.fetchall())


@dataclass
class _QueueMessage:
    msg_id: int
    payload: dict[str, Any]


class MemoryStore(StoreBackend):
    def __init__(self):
        self._lock = threading.Lock()
        self._audit_events: list[dict[str, Any]] = []
        self._queue: list[_QueueMessage] = []
        self._claimed: set[int] = set()
        self._next_msg_id = 1

    def log_audit_event(self, thread_id: str, actor: str, action_type: str, payload: dict[str, Any]) -> str:
        with self._lock:
            event_id = str(uuid.uuid4())
            self._audit_events.append(
                {
                    "id": event_id,
                    "thread_id": thread_id,
                    "actor": actor,
                    "action_type": action_type,
                    "payload": payload,
                    "created_at": time.time(),
                }
            )
            return event_id

    def enqueue_remediation_proposal(self, proposal: dict[str, Any]) -> int:
        with self._lock:
            msg_id = self._next_msg_id
            self._next_msg_id += 1
            self._queue.append(_QueueMessage(msg_id=msg_id, payload=proposal))
            return msg_id

    def claim_proposal(self, msg_id: int) -> dict[str, Any] | None:
        with self._lock:
            if msg_id in self._claimed:
                return None
            for message in self._queue:
                if message.msg_id == msg_id:
                    self._claimed.add(msg_id)
                    return message.payload
            return None

    def release_proposal(self, msg_id: int) -> None:
        with self._lock:
            self._claimed.discard(msg_id)

    def archive_proposal(self, msg_id: int) -> None:
        with self._lock:
            self._queue = [m for m in self._queue if m.msg_id != msg_id]
            self._claimed.discard(msg_id)

    def read_and_archive_proposal(self, msg_id: int) -> dict[str, Any] | None:
        message = self.claim_proposal(msg_id)
        if message is not None:
            self.archive_proposal(msg_id)
        return message

    def count_recent_audit(self, action_type: str, namespace: str, workload: str, within_seconds: int, reason: str | None = None) -> int:
        cutoff = time.time() - within_seconds
        with self._lock:
            return sum(
                1
                for e in self._audit_events
                if e["action_type"] == action_type
                and e["created_at"] > cutoff
                and e["payload"].get("namespace") == namespace
                and e["payload"].get("deployment_name") == workload
                and (reason is None or e["payload"].get("reason") == reason)
            )

    def list_audit_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._audit_events)


_active_store: StoreBackend | None = None
_fallback_store: MemoryStore | None = None
_fallback_retry_at = 0.0
FALLBACK_RETRY_SECONDS = 60


def _connect_postgres() -> PostgresStore:
    pg = PostgresStore(settings.database_url)
    pg.ping()
    return pg


def get_store() -> StoreBackend:
    """Return the active store.

    ``postgres`` is strict: if the database is unreachable this raises
    StoreUnavailable and nothing is cached, so the next call retries.
    ``auto`` falls back to a process-local memory store but keeps retrying Postgres
    every FALLBACK_RETRY_SECONDS instead of staying on memory forever.
    ``memory`` is always memory.
    """
    global _active_store, _fallback_store, _fallback_retry_at
    if _active_store is not None:
        return _active_store

    mode = settings.havcon_store.strip().lower()
    if mode == "memory":
        _active_store = MemoryStore()
        return _active_store

    if mode not in {"postgres", "auto"}:
        logger.warning("Unknown HAVCON_STORE=%s. Using in-memory store.", mode)
        _active_store = MemoryStore()
        return _active_store

    if mode == "auto" and _fallback_store is not None and time.time() < _fallback_retry_at:
        return _fallback_store

    try:
        _active_store = _connect_postgres()
        _fallback_store = None
        return _active_store
    except Exception as exc:
        if mode == "postgres":
            raise StoreUnavailable(f"HAVCON_STORE=postgres but the database is unreachable: {exc}") from exc
        logger.warning("Postgres unavailable (%s). Using in-memory store; will retry in %ss.", exc, FALLBACK_RETRY_SECONDS)
        if _fallback_store is None:
            _fallback_store = MemoryStore()
        _fallback_retry_at = time.time() + FALLBACK_RETRY_SECONDS
        return _fallback_store


def reset_store_for_tests(store: StoreBackend | None = None):
    global _active_store, _fallback_store, _fallback_retry_at
    _active_store = store
    _fallback_store = None
    _fallback_retry_at = 0.0
