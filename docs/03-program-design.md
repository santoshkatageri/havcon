# 03 · Program design and test seams

These paths and interfaces are proposals. Preserve the existing Python factory and add small adapters rather than rewriting the runtime. Use the project’s typed model conventions.

## Module layout in Havcon

| Proposed path | Responsibility |
|---|---|
| src/domain/release.py | Identity, immutable revision, evidence, hold decision and approval types |
| src/services/release.py | Correlate attempts, compute a deterministic verdict, expose reasons and expiry |
| src/services/delegation.py | Verify the grant, lease idempotently and reconcile a lost response |
| src/adapters/operations.py | Resolve pinned automation definitions and submit typed jobs to an external executor |
| src/api/releases.py | Authenticated scoped release history and decision endpoints |
| frontend/src/releases/ | Read-only timeline, source links, missing signals and later approval UI |
| factory/execution_feedback.py and factory/reward_memory.py | Ingestion, evidence matching, reward history and routing |
| factory/postgres_feedback.py | PostgreSQL implementation of the existing RewardStore contract |
| src/workflows/incident.py | Resumable incident workflow with explicit human checkpoints |

The ops repository owns SQL migration execution, controller setup, runner installation, pipeline definitions, policy bundles, credentials and scheduled jobs. Version any schema changes against the application contract.

## Proposed typed contracts

```text
Scope(org_id: UUID, project_id: UUID, environment: str, target_id: str)
Revision(source_sha: str, ops_sha: str, artifact_digest: str, plan_digest: str)
ExecutionRequest(id: UUID, scope: Scope, revision: Revision, workflow_id: str,
                 principal_id: str, grant_id: UUID, expires_at: datetime,
                 budget_micros: int, currency: str, idempotency_key: str)
Observation(source: str, run_id: str, attempt: int, event_id: str,
            scope: Scope, revision: Revision, observed_at: datetime,
            identity_id: str, signal: str, result: str, evidence_digest: str)
Decision(state: HOLD | REVIEW_READY, reasons: list[str],
         evidence_ids: list[UUID], policy_digest: str, expires_at: datetime)
Approval(scope: Scope, revision: Revision, action: str, approver_id: str,
         decision_digest: str, policy_digest: str, expires_at: datetime)
Lease(job_id: UUID, runner_id: str, fence: int, expires_at: datetime)
```

Use UTC timestamps, immutable IDs, schema versions and explicit units. Resolve the principal from verified authentication. Derive the expected tenant and workflow from authorized configuration. Do not trust an asserted organization, permission or cost in an event. For plan hashes, compare the exact encrypted saved artifact by a digest of its approved bytes. Define the approval point accurately. Reviewing a configuration before generating a plan does not constitute review of the plan itself.

| Interface | Guarantees and failures |
|---|---|
| verify_event(raw: bytes, headers: Mapping[str,str]) → Observation | Verify source, signature, replay window, scope and schema. Reject invalid events before storage. |
| ingest(event: Observation) → UUID | Return the existing event ID on replay. Quarantine conflicting payloads for the same identity. |
| evaluate(scope: Scope, revision: Revision, events: Sequence[Observation], now: datetime) → Decision | Fixed testable gates outrank model output. No signals, wrong target, stale evidence or mismatch produce HOLD. |
| authorize(request: ExecutionRequest, approval: Approval) → Lease | Bind exact action and plan to approver, audience, policy, expiry and target. Reject self-approval, replay or exhausted budget. |
| dispatch(request: ExecutionRequest, lease: Lease) → str | Return an external run ID. On timeout query by idempotency key before retrying. Reject outdated lease fences. |
| retrieve(scope: Scope, paths: Sequence[str], query: str, limit: int) → list[Lesson] | Authorize before vector or text search. Return source, confidence and expiry. Exclude withdrawn lessons. |
| record_result(event: Observation) → RewardRecord | Record cause, independent evidence, algorithm version, numeric reward and missing signals. Do not infer unavailable metrics. |

Return explicit domain errors such as InvalidEvidence, ScopeMismatch, ApprovalExpired, BudgetExceeded, LeaseLost and OutcomeUnknown. Unknown execution status requires reconciliation. It must never automatically repeat a destructive operation.

## Durable records and events

- Every table carries a tenant key. Use composite foreign keys, row-level security, restricted non-owner application roles and negative tests. Apply the same scope to embeddings, caches, queues, backups and exports.
- execution.runs, stages, attempts and events carry external repository identity, workflow, run, attempt, timestamps and revision. Uniqueness includes tenant, repository, source, run and attempt. Maintain a separate delivery/event key for individual observations. Compare payload hashes on duplicates.
- governance.approvals and audit_events record subject, decision, policy and plan digest, action, target and result. Maintain a tamper-evident audit sink with independent write restrictions.
- learning.trajectories, rewards, lessons and routing_scores retain signal provenance. knowledge.documents, chunks and embeddings carry access policy, source version and expiry. FinOps records distinguish estimates from reconciled cost.
- Use a transactional outbox for committed changes. Workers consume at least once, acknowledge after durable writes and quarantine exhausted retries. Sign callbacks. Schedule reconciliation of missed events and expiring leases.
- Separate checkpoint state from evidence. Resume at the last committed safe step. Never serialize provider credentials or unfiltered shell output into either store.

## Offline proof

### First delivery contract

The first slice owns only `factory/replay.py` and `tests/test_replay.py`. Provide an importable, deterministic replay function and a fixture-driven test using [the four release attempts](09-replay-cases.md). Keep the test data in the test file. The replay function must accept synthetic events and return distinct attempts, failure stages, conflicts and the latest attempt per run. Include scope, repository, workflow run and attempt number in identity. Preserve probes separately. Do not introduce an application dependency, contact a provider, mint an approval, persist a reward or modify the existing runner.

For every slice, read the matching goal in [the queue](04-slices.md). Use fakes and the existing development dependencies. Keep credential access, cloud calls, external communications, provisioning, release operations and production data out of the development run. If a required dependency, ownership boundary or independent check is unavailable, record the blocker and stop. Do not edit the plan to release more work.

Inject a fake clock, deterministic model, mocked GitHub and Jenkins clients, signed event fixtures, an in-memory queue, a fake key service and simulated infrastructure. Include stale approvals, out-of-order events, missing logs, quota exhaustion, cross-tenant replay, lost worker, bad cost units, malicious log instructions and duplicate billing events. Run integration tests only against explicitly isolated dependencies. Prove restore, concurrency and row isolation against real PostgreSQL before migration.
