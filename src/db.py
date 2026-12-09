from __future__ import annotations

from typing import Any

from src.store import get_store


def log_audit_event(thread_id: str, actor: str, action_type: str, payload: dict[str, Any]) -> str:
    return get_store().log_audit_event(thread_id, actor, action_type, payload)


def enqueue_remediation_proposal(proposal: dict[str, Any]) -> int:
    return get_store().enqueue_remediation_proposal(proposal)


def read_and_archive_proposal(msg_id: int) -> dict[str, Any] | None:
    return get_store().read_and_archive_proposal(msg_id)
