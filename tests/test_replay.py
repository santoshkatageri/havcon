from dataclasses import replace

import pytest

from factory.replay import Attempt, AttemptKey, Probe, Replay

SCOPE = "tenant/project/verification/target"
REPO = "example/game"
WORKFLOW = "release"


def key(run: str, attempt: int) -> AttemptKey:
    return AttemptKey(SCOPE, REPO, WORKFLOW, run, attempt)


PLAN = Attempt(key("A", 1), "plan", "failure")
CREATE = Attempt(key("B", 1), "create", "failure")
REFRESH = Attempt(key("B", 2), "refresh", "failure")
RECONCILE = Attempt(key("B", 3), "reconcile", "no-change-success")
HEALTHY = Probe(REFRESH.key, healthy=True)


def test_replay_preserves_four_attempts_and_is_idempotent() -> None:
    replay = Replay()
    trace = [PLAN, CREATE, HEALTHY, REFRESH, RECONCILE]
    assert replay.ingest(trace) == 4
    assert replay.attempts == (PLAN, CREATE, REFRESH, RECONCILE)
    assert replay.probes == (HEALTHY,)
    assert replay.ingest(trace) == 0
    assert replay.attempts == (PLAN, CREATE, REFRESH, RECONCILE)
    assert replay.probes == (HEALTHY,)
    assert replay.conflicts == ()


def test_late_failure_does_not_supersede_later_attempt() -> None:
    replay = Replay()
    assert replay.ingest([RECONCILE, CREATE, REFRESH, REFRESH]) == 3
    assert replay.latest(SCOPE, REPO, WORKFLOW, "B") == RECONCILE
    assert replay.attempts == (CREATE, REFRESH, RECONCILE)


def test_healthy_probe_is_not_workflow_success() -> None:
    replay = Replay()
    assert replay.ingest([PLAN, CREATE, REFRESH, HEALTHY]) == 3
    assert {attempt.outcome for attempt in replay.attempts} == {"failure"}
    assert replay.latest(SCOPE, REPO, WORKFLOW, "B") == REFRESH


def test_conflicting_replay_preserves_first_outcome() -> None:
    replay = Replay()
    assert replay.ingest([REFRESH]) == 1
    conflicting = replace(REFRESH, outcome="success")
    assert replay.ingest([conflicting, conflicting]) == 0
    assert replay.conflicts == (REFRESH.key,)
    assert replay.attempts == (REFRESH,)


def test_same_run_and_attempt_are_distinct_across_scope_repo_and_workflow() -> None:
    replay = Replay()
    others = [
        replace(REFRESH, key=replace(REFRESH.key, **{field: "other"}))
        for field in ("scope", "repository", "workflow")
    ]
    assert replay.ingest([REFRESH, *others]) == 4
    assert replay.latest(SCOPE, REPO, WORKFLOW, "B") == REFRESH
    assert replay.latest("missing", REPO, WORKFLOW, "B") is None


@pytest.mark.parametrize("field", ["scope", "repository", "workflow", "run"])
def test_latest_excludes_higher_attempts_outside_requested_identity(field: str) -> None:
    replay = Replay()
    higher = replace(REFRESH, key=replace(REFRESH.key, attempt=9, **{field: "other"}))
    assert replay.ingest([higher]) == 1
    assert replay.latest(SCOPE, REPO, WORKFLOW, "B") is None
    assert replay.ingest([REFRESH]) == 1
    assert replay.latest(SCOPE, REPO, WORKFLOW, "B") == REFRESH
