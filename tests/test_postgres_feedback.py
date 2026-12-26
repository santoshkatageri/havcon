"""Offline contract tests for PostgresRewardStore with a deterministic fake; integration tests are opt-in."""

from __future__ import annotations

import json
import os
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import pytest

from factory import execution_feedback
from factory import postgres_feedback as pf
from factory.postgres_feedback import (
    ExecutionConflict,
    PostgresRewardStore,
    Scope,
    ScopeError,
)
from factory.reward_memory import (
    JsonRewardStore,
    RewardStore,
    TrajectoryRecord,
    record_trajectory,
    top_lessons,
)
from factory.worktree_map import Finding, WorkspaceSpec

A, B = Scope("t1", "p1"), Scope("t2", "p2")
WHEN = datetime(2026, 1, 1, tzinfo=UTC)
REPO, WORKFLOW = "acme/app", ".github/workflows/deploy.yml"


class CommitLost(ConnectionError):
    pass


class LockTimeout(RuntimeError):
    """Stand-in for PostgreSQL's lock_not_available when lock_timeout expires."""


class FakeDatabase:
    """Committed state, per-role grants (the RLS stand-in), row locks and injectable commit failures."""

    def __init__(self, grants: dict[str, list[Scope]]) -> None:
        self.grants = grants
        self.memory: dict[Scope, str] = {}
        self.row_locks: defaultdict[Scope, threading.Lock] = defaultdict(threading.Lock)
        self.mutex = threading.Lock()
        self.fail_commit: str | None = None  # "before" drops the commit, "after" applies it then errors
        self.lock_wait = 5.0  # seconds the fake grants for `lock_timeout` (shortened by tests)

    def factory(self, role: str) -> Any:
        return lambda: FakeConnection(self, role)


class FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class FakeConnection:
    def __init__(self, db: FakeDatabase, role: str) -> None:
        self.db, self.role = db, role
        self.memory: dict[Scope, str] = {}
        self.held: list[Scope] = []
        self.wrote = False
        self.settings: list[str] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        try:
            yield
            self._commit()
        finally:
            self.memory, self.wrote, self.settings = {}, False, []  # SET LOCAL ends with the transaction
            for scope in self.held:
                self.db.row_locks[scope].release()
            self.held = []

    def _commit(self) -> None:
        with self.db.mutex:
            mode = None
            if self.wrote:  # read-only transactions leave the injected fault pending
                mode, self.db.fail_commit = self.db.fail_commit, None
            if mode == "before":
                raise CommitLost("connection lost before commit")
            self.db.memory.update(self.memory)
        if mode == "after":
            raise CommitLost("connection lost after commit")

    def _lock(self, scope: Scope) -> None:
        if scope not in self.held:
            if not self.db.row_locks[scope].acquire(timeout=self.db.lock_wait):
                raise LockTimeout("canceling statement due to lock timeout")
            self.held.append(scope)

    def execute(self, sql: str, params: tuple[str, ...] = ()) -> FakeCursor:
        if sql in pf.TIMEOUT_SQL:
            self.settings.append(sql)
            return FakeCursor([])
        assert self.settings == list(pf.TIMEOUT_SQL), "statement before bounded waits were set"
        granted = self.db.grants.get(self.role, [])
        if sql == pf.SCOPE_SQL:
            return FakeCursor([tuple(s) for s in granted])
        scope = Scope(*params[:2]) if sql != pf.WRITE_SQL else Scope(*params[1:])
        if scope not in granted:  # RLS: rows outside the role's scope are invisible and unwritable
            if sql in (pf.READ_SQL, pf.LOCK_SQL):
                return FakeCursor([])
            raise PermissionError("row-level security violation")
        if sql == pf.ENSURE_SQL:
            self._lock(scope)  # ON CONFLICT waits on a concurrent uncommitted insert
            self.memory.setdefault(scope, self.db.memory.get(scope, "{}"))
            return FakeCursor([])
        if sql in (pf.READ_SQL, pf.LOCK_SQL):
            if sql == pf.LOCK_SQL:
                self._lock(scope)
            doc = self.memory.get(scope, self.db.memory.get(scope))
            return FakeCursor([] if doc is None else [(doc,)])
        if sql == pf.WRITE_SQL:
            assert scope in self.held, "write without row lock"
            self.memory[scope] = params[0]
            self.wrote = True
            return FakeCursor([])
        raise AssertionError(f"unexpected SQL: {sql}")


def run(slice_id: str, reward: float = -0.5, blocker: str = "leak") -> TrajectoryRecord:
    return TrajectoryRecord(
        slice_id=slice_id, builder="b", enforcer="e", owned_paths=["factory/x.py"], reward=reward,
        rtie_rounds=1, tokens_used=10, recorded_at=WHEN,
        blockers=[Finding(vector="security", path="factory/x.py", message=blocker)],
    )


def workflow_run(run_id: int, attempt: int = 1, conclusion: str = "failure") -> dict[str, Any]:
    return {
        "id": run_id, "run_attempt": attempt, "status": "completed", "conclusion": conclusion,
        "head_sha": "a" * 40, "updated_at": "2026-01-01T00:00:00Z", "path": WORKFLOW,
        "event": "push", "head_branch": "main",
        "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
    }


class FakeGitHub:
    """Mocked `gh` operations: run listing, per-attempt payloads and (empty) failed logs."""

    def __init__(self, runs: list[dict[str, Any]]) -> None:
        self.runs = runs
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        if args[:2] == ["api", "--paginate"]:
            return json.dumps([{"workflow_runs": self.runs}])
        if args[0] == "api":
            run_id, attempt = int(args[1].split("/")[-3]), int(args[1].split("/")[-1])
            return json.dumps(workflow_run(run_id, attempt))
        return ""


def bind(store: RewardStore) -> None:
    with store.transaction() as memory:
        memory.github_repo, memory.github_workflow = REPO, WORKFLOW


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase({"app_a": [A], "app_b": [B], "app_both": [A, B]})


def pg(db: FakeDatabase, role: str = "app_a", scope: Scope = A) -> PostgresRewardStore:
    return PostgresRewardStore(scope, db.factory(role))


@pytest.fixture(params=["postgres", "json"])
def make_store(request: pytest.FixtureRequest, db: FakeDatabase, tmp_path: Path) -> Any:
    if request.param == "postgres":
        return lambda: pg(db)
    spec = WorkspaceSpec(repo="demo", base_dir=tmp_path)
    spec.root.mkdir(parents=True, exist_ok=True)
    return lambda: JsonRewardStore(spec)


def test_rollback_and_fresh_instance_read_same_counts(make_store: Any) -> None:
    store: RewardStore = make_store()
    record_trajectory(store, run("s1"))
    with pytest.raises(RuntimeError), store.transaction() as memory:
        memory.trajectories.append(run("partial"))
        raise RuntimeError("import failed")
    fresh = make_store().read()
    assert [t.slice_id for t in fresh.trajectories] == ["s1"]
    assert [x.hits for x in top_lessons(make_store(), ["factory"])] == [1]


def test_sync_dedups_exact_attempts_and_repeat_adds_zero(make_store: Any) -> None:
    store: RewardStore = make_store()
    bind(store)
    gh = FakeGitHub([workflow_run(7, attempt=2), workflow_run(8, conclusion="success")])
    assert execution_feedback.sync(store, REPO, gh) == 3
    assert execution_feedback.sync(make_store(), REPO, gh) == 0
    memory = make_store().read()
    assert sorted(memory.executions) == [f"{REPO}:7:1", f"{REPO}:7:2", f"{REPO}:8:1"]
    assert [x.hits for x in memory.lessons] == [2]


def test_sync_rechecks_key_under_lock_after_stale_read(db: FakeDatabase) -> None:
    bind(pg(db))
    stale = pg(db).read()
    assert execution_feedback.sync(pg(db), REPO, FakeGitHub([workflow_run(7)])) == 1
    store = pg(db)
    store.read = lambda: stale  # type: ignore[method-assign]  # concurrent syncer saw no executions
    assert execution_feedback.sync(store, REPO, FakeGitHub([workflow_run(7)])) == 0
    memory = pg(db).read()
    assert len(memory.executions) == 1 and [x.hits for x in memory.lessons] == [1]


def test_identical_repeat_adds_zero_without_refetch(db: FakeDatabase) -> None:
    bind(pg(db))
    assert execution_feedback.sync(pg(db), REPO, FakeGitHub([workflow_run(7, attempt=2)])) == 2
    gh = FakeGitHub([workflow_run(7, attempt=2)])
    assert execution_feedback.sync(pg(db), REPO, gh) == 0
    assert gh.calls == [gh.calls[0]]  # listing only: no past-attempt refetch, no log fetch
    assert pg(db).read().execution_conflicts == {}


@pytest.mark.parametrize(("change", "fields"), [
    ({"conclusion": "success"}, ["conclusion"]),
    ({"head_sha": "b" * 40, "path": ".github/workflows/other.yml"}, ["head_sha", "workflow"]),
])
@pytest.mark.parametrize("race", [False, True])
def test_conflicting_duplicate_is_rejected_and_recorded(
        db: FakeDatabase, change: dict[str, Any], fields: list[str], race: bool) -> None:
    bind(pg(db))
    stale = pg(db).read()
    assert execution_feedback.sync(pg(db), REPO, FakeGitHub([workflow_run(7)])) == 1
    original = pg(db).read()
    key = f"{REPO}:7:1"
    for _ in range(2):  # repeated rejection keeps evidence idempotent
        store = pg(db)
        if race:  # the snapshot predates the record, so the conflict surfaces under the row lock
            store.read = lambda: stale  # type: ignore[method-assign]
        gh = FakeGitHub([{**workflow_run(7), **change, "updated_at": "2026-02-01T00:00:00Z"}])
        with pytest.raises(execution_feedback.AttemptConflict, match="7:1"):
            execution_feedback.sync(store, REPO, gh)
        assert race or len(gh.calls) == 1  # snapshot path rejects before any log fetch
        memory = pg(db).read()
        assert memory.executions == original.executions and memory.lessons == original.lessons
        assert memory.execution_conflicts == {key: fields}  # field names only, no payload values


def test_timestamp_only_difference_is_identical(db: FakeDatabase) -> None:
    bind(pg(db))
    execution_feedback.sync(pg(db), REPO, FakeGitHub([workflow_run(7)]))
    moved = FakeGitHub([{**workflow_run(7), "updated_at": "2026-03-01T00:00:00Z", "path": f"{WORKFLOW}@main"}])
    assert execution_feedback.sync(pg(db), REPO, moved) == 0
    assert pg(db).read().execution_conflicts == {}


def test_lock_wait_is_bounded_and_fails_closed(db: FakeDatabase) -> None:
    bind(pg(db))
    committed = dict(db.memory)
    db.lock_wait = 0.01
    with db.row_locks[A], pytest.raises(LockTimeout):  # another transaction holds the row
        record_trajectory(pg(db), run("blocked"))
    assert db.memory == committed


@pytest.mark.parametrize("mutation", ["replace", "edit_in_place", "delete"])
def test_stored_execution_mutation_fails_and_rolls_back(db: FakeDatabase, mutation: str) -> None:
    bind(pg(db))
    execution_feedback.sync(pg(db), REPO, FakeGitHub([workflow_run(7)]))
    committed = dict(db.memory)
    key = f"{REPO}:7:1"
    with pytest.raises(ExecutionConflict), pg(db).transaction() as memory:
        memory.trajectories.append(run("side-effect"))
        if mutation == "replace":
            memory.executions[key] = memory.executions[key].model_copy(update={"reward": 1})
        elif mutation == "edit_in_place":
            memory.executions[key].lesson = "forged"
        else:
            del memory.executions[key]
    assert db.memory == committed


def test_read_is_scoped_and_empty_scope_reads_empty(db: FakeDatabase) -> None:
    record_trajectory(pg(db), run("s1"))
    assert pg(db, "app_b", B).read().trajectories == []
    assert [t.slice_id for t in pg(db).read().trajectories] == ["s1"]


@pytest.mark.parametrize(("role", "scope"), [("app_b", A), ("app_both", A), ("unknown", A)])
def test_mismatched_database_scope_fails_closed(db: FakeDatabase, role: str, scope: Scope) -> None:
    store = pg(db, role, scope)
    with pytest.raises(ScopeError):
        store.read()
    with pytest.raises(ScopeError):
        record_trajectory(store, run("s1"))
    assert db.memory == {}


def test_concurrent_writers_lose_nothing(db: FakeDatabase) -> None:
    bind(pg(db))
    barrier = threading.Barrier(2)

    def writer(name: str) -> None:
        store = pg(db)
        barrier.wait()
        for i in range(25):
            record_trajectory(store, run(f"{name}-{i}"))
        execution_feedback.sync(store, REPO, FakeGitHub([workflow_run(i) for i in range(10)]))

    threads = [threading.Thread(target=writer, args=(n,)) for n in ("x", "y")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    memory = pg(db).read()
    assert len(memory.trajectories) == 50 and len(memory.executions) == 10
    assert sorted(x.hits for x in memory.lessons) == [10, 50]


@pytest.mark.parametrize("mode", ["before", "after"])
def test_unknown_commit_outcome_retry_records_exactly_once(db: FakeDatabase, mode: str) -> None:
    bind(pg(db))
    gh = FakeGitHub([workflow_run(7)])
    db.fail_commit = mode
    with pytest.raises(CommitLost):
        execution_feedback.sync(pg(db), REPO, gh)
    assert execution_feedback.sync(pg(db), REPO, gh) == (1 if mode == "before" else 0)
    memory = pg(db).read()
    assert len(memory.executions) == 1 and [x.hits for x in memory.lessons] == [1]


# Integration: run only under supervision against a disposable database prepared outside Havcon.
# Opt in with `-m integration`; connection strings come from the environment, never from this file.


@pytest.fixture
def live() -> Any:
    psycopg = pytest.importorskip("psycopg")
    names = ("HAVCON_PG_TEST_DSN", "HAVCON_PG_TEST_TENANT", "HAVCON_PG_TEST_PROJECT")
    if not all(os.environ.get(n) for n in names):
        pytest.skip("disposable PostgreSQL fixture not configured")
    dsn, tenant, project = (os.environ[n] for n in names)
    default_scope = Scope(tenant, project)
    return lambda scope=default_scope: PostgresRewardStore(scope, lambda: psycopg.connect(dsn))


@pytest.mark.integration
def test_live_rollback_concurrency_and_fresh_read(live: Any) -> None:
    before = len(live().read().trajectories)
    with pytest.raises(RuntimeError), live().transaction() as memory:
        memory.trajectories.append(run("partial"))
        raise RuntimeError("import failed")

    def writer(name: str) -> None:
        for i in range(10):
            record_trajectory(live(), run(f"{name}-{i}"))

    threads = [threading.Thread(target=writer, args=(n,)) for n in ("x", "y")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(live().read().trajectories) == before + 20


@pytest.mark.integration
def test_live_role_cannot_bind_another_scope(live: Any) -> None:
    with pytest.raises(ScopeError):
        live(Scope("havcon-it-other-tenant", "other")).read()
