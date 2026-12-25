# Stage 0 proposal: PostgreSQL storage contract for feedback memory

Status: proposal only. This branch changes documentation only; it adds no code, schema, migration, infrastructure or other live action. It sets out the contract that the later `storage` slice (`factory/postgres_feedback.py`, `tests/test_postgres_feedback.py`, see docs/04-slices.md) has to meet. It deliberately does not pick a table layout, lock strategy or driver yet.

## 1. Existing contract to preserve

`factory/reward_memory.py` defines `RewardStore` with two operations:

- `read() -> RlMemory` returns a consistent snapshot. `JsonRewardStore` takes a shared lock and returns everything. It does no scoping. Callers narrow the result themselves: `top_lessons` filters by overlapping `owned_paths`, and `recommend_pair` filters by `context`.
- `transaction() -> ContextManager[RlMemory]` is an exclusive read-modify-write. The JSON store holds `LOCK_EX`, yields the loaded memory and writes it back atomically only when the block exits normally. An exception means nothing is written. `record_trajectory` relies on this to append a trajectory and to create or reinforce lessons (`hits`, `last_seen`) in the same unit.

A PostgreSQL adapter must keep these semantics for existing callers: a snapshot read, an all-or-nothing transaction, no lost updates and identical `top_lessons` ordering. Two changes are new and must be explicit:

- **Scope.** Every store instance is bound to one trusted `(tenant, project)` at construction time. Both `read()` and `transaction()` return only that scope's data. Scope is never a parameter that callers pass per call.
- **Size.** Loading and rewriting the whole `RlMemory` doesn't scale. The adapter may narrow the Protocol later, for example with scoped queries and append and upsert operations. Any such change needs its own reviewed amendment, with `JsonRewardStore` kept passing the same tests.

## 2. Attempt identity and dedup

- Identity is repository-neutral: tenant, project, repository identity (provider-qualified stable ID, not a display name), source, workflow, run and attempt, as set out in docs/03-program-design.md. Each individual observation also gets its own delivery/event key.
- A write is idempotent by identity. If a duplicate arrives with the same payload hash, the write is a no-op and adds zero records. If a duplicate arrives with a different hash, it is rejected and recorded as a conflict. It never silently replaces the original. A late or probe attempt cannot supersede a recorded later attempt (see the docs/09 replay cases).
- Deduplication must be atomic under concurrency. Two clients writing the same or different attempts at the same time must produce exactly one record per identity, lose no records, and reinforce each lesson by the correct number of hits. The enforcement mechanism, such as constraints, locking or isolation level, belongs to the implementation slice. It must be proven by the tests in §7, not assumed.

## 3. Failure, rollback and restart

- Any exception inside `transaction()` rolls back the whole unit: the trajectory, the lessons and the dedup markers. Partial imports never become visible.
- A connection loss or process kill during a commit leaves either the full commit or nothing. If the commit outcome is unknown, a fresh store after restart reads by the exact attempt identity (§2). If the attempt is already committed, repeating it is a no-op. If not, a retry records it exactly once.
- Timeouts are bounded and fail closed. The adapter never falls back to the JSON store or to a broader scope when the database fails.

## 4. Scope enforcement and least privilege

- The trusted scope is derived from verified authentication plus authorized configuration (docs/03). It is never taken from event payloads or from arguments a caller asserts.
- Isolation is enforced by the database, not only by the adapter. The application connects as a restricted, non-owner, non-superuser role without `BYPASSRLS`. Row-level security policies on every table, plus composite tenant/project keys, limit rows to the bound scope. Scope must be bound by something the application role cannot change on its own. Infrastructure owners choose the mechanism, and the tests in §7 must show it holds.
- The application role gets only the DML it needs, with no DDL, ownership or grant rights. Migrations run under a separate owner role. Identity data lives in a separate database and role (docs/02).
- Credentials and connection settings are external runtime configuration from the customer-selected secret manager. They never appear in Havcon code, the repository, user config files or fixtures. Database credentials are kept apart from user and project config so a config edit can't widen access.

## 5. Data hygiene, correction and retention

- No secrets and no raw logs are stored. Only sanitized, structured fields and evidence digests go in. Large sanitized evidence goes to protected object storage by digest. Error messages and adapter logs leave out DSNs, credentials and payload bodies.
- Correction is append-only. A correction record references the original identity and gives a reason. Rewards and lessons are then recomputed from the corrected history. Rows are not edited in place.
- Retention is configured per scope: a time limit for trajectories and evidence references, with lessons decaying or expiring by `last_seen`. Deletion and export apply the same scope to backups, embeddings and caches (docs/03). Retention values are supplied operational policy, not hard-coded.

## 6. Ownership

| Owner | Responsibility |
|---|---|
| Havcon | The adapter that implements `RewardStore`, the schema as a reviewed proposal artifact, the deterministic fake and all tests |
| ship-boring-ops or equivalent | All PostgreSQL infrastructure (Terraform by default), roles and grants, running migrations, networking, backups, restore drills, monitoring |

Havcon may propose infrastructure changes but cannot approve or apply them. The user's reference deployment is self-managed PostgreSQL on private networking with no public endpoint. Supabase or other managed variants come later and must pass the same contract (docs/02).

## 7. Acceptance gates

1. **Deterministic offline fake.** An in-memory implementation of the same contract runs in default `pytest` with no network. It covers scoped read, rollback on exception, idempotent replay that adds zero, rejection of conflicting hashes, the late/probe supersede rules, concurrent writers with no lost records and correct hit counts, and fresh-instance restart reads with equal counts. The same suite also runs against `JsonRewardStore` where the semantics apply.
2. **Integration against a disposable database.** A separately marked test, skipped by default, runs only against a disposable PostgreSQL database that is provisioned and supervised outside Havcon. It is given by external configuration. It repeats gate 1 with real concurrent connections and a process kill during commit.
3. **Independent cross-scope checks.** Tests running as the application role assert that a store bound to one scope reads and writes only that scope's rows, that no other tenant's or project's data is visible or modifiable, that the role has no DDL, ownership or grant rights, and that a failed transaction leaves no partial records. A reviewer other than the adapter author runs or verifies these checks.
4. **Verified backup/restore before promotion.** Storage is not promoted to the system of record until the operator restores a backup into an isolated database and shows that the gate 1 counts and scope isolation hold on the restored copy. The operator records the result as evidence.
5. **No live actions in this branch.** This branch contains documentation only.
