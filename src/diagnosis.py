"""Pure, deterministic failure classification used by the offline analysis path
and by remediation planning. No cluster or LLM access in here."""
from __future__ import annotations

import re

CRASH_REASONS = (
    # Highest priority first: when a pod shows several, the earlier one is the root cause.
    "OOMKilled",
    "ImagePullBackOff",
    "ErrImagePull",
    "CreateContainerConfigError",
    "CrashLoopBackOff",
    "Unschedulable",
    "ReadinessProbeFailing",
)

_LOG_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("missing_env", re.compile(r"(missing|required|not set|undefined).{0,40}(env|environment|variable|config)|(env|variable|config).{0,40}(missing|required|not set)", re.I),
     "the process exits because required configuration/environment is missing or invalid"),
    ("bad_command", re.compile(r"executable file not found|no such file or directory|exec format error|command not found|permission denied", re.I),
     "the container command/entrypoint cannot be executed"),
    ("oom_log", re.compile(r"out of memory|memoryerror|cannot allocate memory|exceeded memory", re.I),
     "the process ran out of memory"),
    ("conn_refused", re.compile(r"connection refused|could not connect|timed out", re.I),
     "the process cannot reach a dependency it needs at startup"),
]


def classify_logs(logs: str) -> tuple[str, str]:
    for code, pattern, text in _LOG_PATTERNS:
        if pattern.search(logs or ""):
            return code, text
    return "unknown_exit", "the process exits with a non-zero status; the logs do not name a specific cause"


def pick_reason(pod_reason: str, container_reasons: list[str], ready_failing: bool = False) -> str:
    reasons = set(container_reasons)
    if pod_reason:
        reasons.add(pod_reason)
    if ready_failing:
        reasons.add("ReadinessProbeFailing")
    for candidate in CRASH_REASONS:
        if candidate in reasons:
            return candidate
    return ""


def canonical_reason(reason: str) -> str:
    """Collapse equivalent symptoms so dedupe keys stay stable as a pod flaps."""
    if reason == "ErrImagePull":
        return "ImagePullBackOff"
    return reason


READINESS_GRACE_SECONDS = 180


def pod_reason(pod) -> str:
    """The one canonical failure reason of a pod ('' = healthy). Shared by detection and by
    the post-fix health check, so both judge a pod the same way."""
    reasons = [cs.reason for cs in pod.container_statuses if cs.reason]
    not_ready = (
        pod.phase == "Running"
        and pod.age_seconds > READINESS_GRACE_SECONDS
        and any(not cs.ready for cs in pod.container_statuses)
    )
    return canonical_reason(pick_reason(pod.reason, reasons, ready_failing=not_ready))
