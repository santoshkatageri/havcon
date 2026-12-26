"""PostgreSQL `RewardStore` bound to one trusted (tenant, project); contract: docs/feedback-postgres.md.

Expected database contract (provisioned and migrated outside Havcon; this module runs no DDL):

    havcon_feedback_memory(tenant text, project text, document jsonb not null,
                           primary key (tenant, project))
    havcon_feedback_scope            -- view: (tenant, project) granted to current_user, read from an
                                     -- owner-managed grants table keyed by role name

The table has RLS enabled and forced, with policies that admit only rows whose (tenant, project) is in
`havcon_feedback_scope`. The application connects as a restricted login role: non-owner, non-superuser,
no BYPASSRLS, and only SELECT/INSERT/UPDATE on the table plus SELECT on the view. Scope comes from the
role's identity (current_user), which the role can't change. It never comes from a session GUC the caller
sets. The adapter also checks that the database-granted scope is exactly the bound scope and fails closed
otherwise. Credentials and DSNs stay with the injected `connect` factory (external secret manager).

Every transaction first applies fixed `SET LOCAL` lock and statement timeouts (`TIMEOUT_SQL`).

Attempt dedup is the `RlMemory.executions` key (`repo:run_id:attempt`), checked by callers such as
`execution_feedback.sync` under the one row lock taken by `transaction()`. Recorded executions are
append-only: a transaction that replaces or deletes one raises `ExecutionConflict` and rolls back.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

from factory.reward_memory import RlMemory

SCOPE_SQL = "SELECT tenant, project FROM havcon_feedback_scope"
READ_SQL = "SELECT document::text FROM havcon_feedback_memory WHERE tenant = %s AND project = %s"
ENSURE_SQL = (
    "INSERT INTO havcon_feedback_memory (tenant, project, document) VALUES (%s, %s, '{}'::jsonb) "
    "ON CONFLICT (tenant, project) DO NOTHING"
)
LOCK_SQL = READ_SQL + " FOR UPDATE"
WRITE_SQL = "UPDATE havcon_feedback_memory SET document = %s::jsonb WHERE tenant = %s AND project = %s"
# Fixed, transaction-local wait bounds (fail closed on expiry). They bound waits only and play no part in
# authorization. Bounding connection acquisition is the injected `connect` factory's job (external config).
TIMEOUT_SQL = ("SET LOCAL lock_timeout = '5s'", "SET LOCAL statement_timeout = '30s'")


class Scope(NamedTuple):
    tenant: str
    project: str


class ScopeError(RuntimeError):
    """The database-granted scope doesn't match the bound scope."""


class ExecutionConflict(RuntimeError):
    """A transaction replaced or deleted an already recorded execution."""


class PostgresRewardStore:
    """`connect()` returns a new psycopg-compatible connection that logs in as the scope's restricted role."""

    def __init__(self, scope: Scope, connect: Callable[[], Any]) -> None:
        self.scope = scope
        self._connect = connect

    @contextmanager
    def _session(self) -> Iterator[Any]:
        with self._connect() as conn, conn.transaction():
            for setting in TIMEOUT_SQL:  # first, so every later statement and row lock is bounded
                conn.execute(setting)
            granted = [tuple(row) for row in conn.execute(SCOPE_SQL).fetchall()]
            if granted != [tuple(self.scope)]:
                raise ScopeError("database role scope does not match the bound scope")
            yield conn

    def read(self) -> RlMemory:
        with self._session() as conn:
            row = conn.execute(READ_SQL, self.scope).fetchone()
        return RlMemory.model_validate_json(row[0]) if row else RlMemory()

    @contextmanager
    def transaction(self) -> Iterator[RlMemory]:
        with self._session() as conn:
            conn.execute(ENSURE_SQL, self.scope)
            (document,) = conn.execute(LOCK_SQL, self.scope).fetchone()
            memory = RlMemory.model_validate_json(document)
            # Serialized strings are an immutable deep snapshot, unaffected by in-place model edits.
            before = {key: e.model_dump_json() for key, e in memory.executions.items()}
            yield memory
            after = memory.executions
            for key, frozen in before.items():
                if key not in after or after[key].model_dump_json() != frozen:
                    raise ExecutionConflict(f"execution {key} was replaced or deleted")
            conn.execute(WRITE_SQL, (memory.model_dump_json(), *self.scope))
