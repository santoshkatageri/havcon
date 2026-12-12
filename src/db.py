from __future__ import annotations

from typing import Any

from src.store import get_store


def log_audit_event(thread_id: str, actor: str, action_type: str, payload: dict[str, Any]) -> str:
    return get_store().log_audit_event(thread_id, actor, action_type, payload)


def enqueue_remediation_proposal(proposal: dict[str, Any]) -> int:
    return get_store().enqueue_remediation_proposal(proposal)


def read_and_archive_proposal(msg_id: int) -> dict[str, Any] | None:
    return get_store().read_and_archive_proposal(msg_id)


def claim_proposal(msg_id: int) -> dict[str, Any] | None:
    return get_store().claim_proposal(msg_id)


def release_proposal(msg_id: int) -> None:
    get_store().release_proposal(msg_id)


def archive_proposal(msg_id: int) -> None:
    get_store().archive_proposal(msg_id)


def count_recent_audit(action_type: str, namespace: str, workload: str, within_seconds: int, reason: str | None = None) -> int:
    return get_store().count_recent_audit(action_type, namespace, workload, within_seconds, reason)
