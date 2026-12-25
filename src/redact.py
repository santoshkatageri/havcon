"""Best-effort masking of secrets before text leaves the cluster (LLM, Slack, audit rows).

Not a complete data-loss-prevention layer: it masks env values, command/args and the common
secret shapes below. Anything else in free text (logs) can still leak, so treat a third-party
LLM as receiving whatever the workload prints.
"""
from __future__ import annotations

import copy
import re
from typing import Any

MASK = "<redacted>"

_SECRET_KV = re.compile(
    r"(?i)\b([\w.-]*(?:token|secret|passw(?:or)?d|api[_-]?key|credential|authorization)[\w.-]*)(\s*[=:]\s*)(\S+)"
)
_AUTH_HEADER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_URL_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.IGNORECASE)


def redact_text(text: str) -> str:
    text = _URL_CREDENTIALS.sub(rf"\1{MASK}@", text)
    text = _AUTH_HEADER.sub(rf"\1 {MASK}", text)
    return _SECRET_KV.sub(rf"\1\2{MASK}", text)


def redact_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """Copy of a container change set that is safe to store or send: env values and
    command/args (which can embed credentials) are masked; names and references are kept."""
    out = copy.deepcopy(changes)
    env = out.get("env")
    if isinstance(env, list):
        out["env"] = [{**e, "value": MASK} if isinstance(e, dict) and "value" in e else e for e in env]
    for key in ("command", "args"):
        if isinstance(out.get(key), list):
            out[key] = [MASK] * len(out[key])
    return out
