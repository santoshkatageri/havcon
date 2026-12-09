from __future__ import annotations

import json
import logging
import threading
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

    def read_and_archive_proposal(self, msg_id: int) -> dict[str, Any] | None: ...


class StoreBackend(AuditStore, ProposalQueue, Protocol):
    def list_audit_events(self) -> list[dict[str, Any]]: ...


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

    def read_and_archive_proposal(self, msg_id: int) -> dict[str, Any] | None:
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT msg_id, message FROM pgmq.read('remediation_approvals', 30, 50);")
                rows = cur.fetchall()
                target = next((r for r in rows if r["msg_id"] == msg_id), None)

                non_target_ids = [r["msg_id"] for r in rows if r["msg_id"] != msg_id]
                if non_target_ids:
                    cur.execute(
                        "SELECT pgmq.set_vt('remediation_approvals', %s::bigint[], 0);",
                        (non_target_ids,),
                    )

                if not target:
                    conn.commit()
                    return None

                cur.execute("SELECT pgmq.archive('remediation_approvals', %s);", (msg_id,))
                conn.commit()
                return target["message"]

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
                }
            )
            return event_id

    def enqueue_remediation_proposal(self, proposal: dict[str, Any]) -> int:
        with self._lock:
            msg_id = self._next_msg_id
            self._next_msg_id += 1
            self._queue.append(_QueueMessage(msg_id=msg_id, payload=proposal))
            return msg_id

    def read_and_archive_proposal(self, msg_id: int) -> dict[str, Any] | None:
        with self._lock:
            for idx, message in enumerate(self._queue):
                if message.msg_id == msg_id:
                    selected = self._queue.pop(idx)
                    return selected.payload
            return None

    def list_audit_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._audit_events)


_active_store: StoreBackend | None = None


def _build_store() -> StoreBackend:
    mode = settings.kubenivarak_store.strip().lower()
    if mode == "memory":
        return MemoryStore()

    if mode in {"postgres", "auto"}:
        pg = PostgresStore(settings.database_url)
        try:
            pg.ping()
            return pg
        except Exception as exc:
            logger.warning(
                "Postgres store unavailable at startup (%s). Falling back to in-memory store.", exc
            )
            return MemoryStore()

    logger.warning("Unknown KUBENIVARAK_STORE=%s. Using in-memory store.", mode)
    return MemoryStore()


def get_store() -> StoreBackend:
    global _active_store
    if _active_store is None:
        _active_store = _build_store()
    return _active_store


def reset_store_for_tests(store: StoreBackend | None = None):
    global _active_store
    _active_store = store
