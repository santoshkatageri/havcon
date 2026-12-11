"""Approval policy: may HavCon apply a fix without a human?

Single switch, by design: HAVCON_PROD=1 means production and requires a human
approval. Anything else, *including the flag being unset*, auto-applies. A prod
deployment that forgets the flag therefore auto-applies; startup logs and audits
the active mode loudly so that is visible (see announce_mode).
"""
from __future__ import annotations

import logging

from src.config import settings

logger = logging.getLogger(__name__)


def _csv(value: str) -> set[str]:
    return {v.strip() for v in value.split(",") if v.strip()}


def requires_approval() -> bool:
    return bool(settings.havcon_prod)


def is_protected_namespace(namespace: str) -> bool:
    return namespace in _csv(settings.havcon_protected_namespaces)


def watched_namespaces() -> set[str]:
    return _csv(settings.havcon_watch_namespaces)


def auto_apply_allowed(namespace: str) -> tuple[bool, str]:
    if requires_approval():
        return False, "HAVCON_PROD is set: human approval required"
    if is_protected_namespace(namespace):
        return False, f"namespace '{namespace}' is protected"
    return True, "HAVCON_PROD is not set: auto-approve mode"


def announce_mode(store=None) -> str:
    """Log (and audit) the active approval mode. Call once at process start."""
    if requires_approval():
        mode = "HUMAN-APPROVAL (HAVCON_PROD is set)"
        logger.info("Havcon approval mode: %s", mode)
    else:
        mode = "AUTO-APPROVE (HAVCON_PROD is not set)"
        logger.warning(
            "Havcon approval mode: %s. Fixes are applied WITHOUT human approval. "
            "Set HAVCON_PROD=1 on production.", mode
        )
    if store is not None:
        store.log_audit_event("system", "havcon", "approval_mode", {"mode": mode})
    return mode
