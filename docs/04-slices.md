# 04 · Sleepytoken development queue

Only these 14 Havcon core slices are in scope. Replay, evidence, decision, grant, timeline, runner, delegate, view and feedback are done; feedback merged in PR #38 at 52e4850f580cc3a6c96ec019b3807a89a8197e42. Storage is the only queued slice, authorized for offline work only against the [PostgreSQL feedback contract](feedback-postgres.md) merged in PR #37. All remaining slices stay blocked. Release one slice at a time using the [runbook](08-sleepytoken.md). The file order is a proposed review sequence. It does not override dependencies or authorize execution. Storage cannot be promoted until a supervised disposable PostgreSQL integration run and a verified restore pass. Finish and verify storage before considering any later work.

Use Claude Code to build and Codex CLI for independent read-only review. Target 200–400 changed lines per slice. Follow [program design](03-program-design.md). Keep fixtures synthetic and local. Operations, infrastructure, deployments and the AWS pilot remain out of scope.

### replay: Reproduce the parser failure sequence
- owned_paths: factory/replay.py, tests/test_replay.py
- status: done
- goal: Use docs/09-replay-cases.md to implement an offline characterization replay. Preserve four attempts with three failures and one no-change success. Verify repeat import adds zero, late B2 cannot supersede B3, a probe cannot replace B3, and conflicting B2 is rejected. Removing attempt from the key must break the test. No rewards, grants or actions. Run python -m pytest -q tests/test_replay.py.
- Acceptance: `python -m pytest -q tests/test_replay.py`. Four attempts remain four after a second replay. A healthy HTTP response cannot erase the two access failures.

### evidence: Capture immutable release evidence
- owned_paths: src/domain/release.py, tests/test_evidence.py
- depends_on: replay
- status: done
- goal: Implement verify_event and ingest against a fake signer and in-memory store. Reject bad signatures, replay-window violations and altered digests before persistence. Correlate scope, run, attempt, revision and artifact. An identical repeat is a no-op and conflicting data is quarantined. Run python -m pytest -q tests/test_evidence.py.
- Acceptance: `python -m pytest -q tests/test_evidence.py`. Reject altered signatures and a second payload with an existing event key.

### decision: Explain a release hold
- owned_paths: src/services/release.py, tests/test_decision.py
- depends_on: evidence
- status: done
- goal: Implement evaluate with a fixed clock and evidence IDs. HOLD on missing, stale or mismatched evidence, failed release-identity access, or no-change evidence for a changed rollout. Only fresh matching revision, identity and user journey can yield REVIEW_READY. No approval or dispatch. Run python -m pytest -q tests/test_decision.py.
- Acceptance: `python -m pytest -q tests/test_decision.py`. A stale probe, different revision or missing access evidence holds. A full valid set reaches human review only.

### grant: Bind approval to the proposed action
- owned_paths: src/domain/approval.py, tests/test_grant.py, src/services/release.py, tests/test_decision.py
- depends_on: decision
- status: done
- goal: Verify a single-use approval against a fake clock, scope, independent reviewer, policy, revision, action and exact plan digest. Test denial of changed bytes, wrong target, expiry, replay and self-approval. Never issue real credentials. Run python -m pytest -q tests/test_grant.py.
- Acceptance: `python -m pytest -q tests/test_grant.py`. Changing one byte of the plan invalidates the approval.

### timeline: Expose a read-only release timeline
- owned_paths: src/api/releases.py, tests/test_timeline.py, src/services/release.py, tests/test_decision.py
- depends_on: decision
- status: done
- goal: Expose a read-only FastAPI release timeline via an app factory with a simulated principal. Return attempts in stable order and HOLD reasons with evidence IDs. Test that the same release ID in another tenant or project reveals nothing. Run python -m pytest -q tests/test_timeline.py.
- Acceptance: `python -m pytest -q tests/test_timeline.py`. A second project receives no data. A permitted caller sees the exact failed step.

### runner: Lease an authorized task to a runner
- owned_paths: src/services/runners.py, tests/test_runner.py, src/domain/approval.py
- depends_on: grant
- status: done
- goal: Exercise simulated personal and managed leases. Verify owner and project isolation, revocation, stale fence rejection and a hold when no independent reviewer is available. No external CLI invocation or automatic provider fallback. Run python -m pytest -q tests/test_runner.py.
- Acceptance: `python -m pytest -q tests/test_runner.py`. A revoked device loses its lease. Reviewer exhaustion holds the task without weakening independent review.

### delegate: Delegate a pinned operation
- owned_paths: src/services/delegation.py, src/adapters/operations.py, tests/test_delegate.py
- depends_on: grant
- status: done
- goal: Use only a fake operations adapter and authorized immutable workflow references. Test that a lost acknowledgement triggers lookup by idempotency key, produces one job, and rejects an untrusted wrapper or expired grant before dispatch. Run python -m pytest -q tests/test_delegate.py.
- Acceptance: `python -m pytest -q tests/test_delegate.py`. A replay creates one external job. An untrusted wrapper obtains no deployment grant.

### view: Show evidence in the first Havcon UI
- owned_paths: frontend/src/releases/, tests/test_view.py
- depends_on: timeline
- status: done
- goal: Render the read-only timeline using the existing API contract and offline fixtures. Show revision, target, attempt history and hold reasons. Verify empty, denied and stale states, accessible evidence links and no release control. Use a local browser fixture with no external calls. Run python -m pytest -q tests/test_view.py.
- Acceptance: `python -m pytest -q tests/test_view.py`. The browser shows the affected target, commit, hold reason and accessible evidence links. No deploy button is enabled.

### feedback: Reconcile the existing Stage 7 candidate
- owned_paths: factory/execution_feedback.py, factory/reward_memory.py, factory/cli.py, factory/run.py, tests/test_execution_feedback.py
- depends_on: replay
- status: done
- goal: After reconciliation, reuse the reviewed Stage 7 implementation where available. Verify that each workflow attempt is counted once, untrusted log content stays out of prompts, and only the same PR and exact commit affect harness selection. Use offline fixtures and retain existing memory formats. Run python -m pytest -q tests/test_execution_feedback.py.
- Acceptance: `python -m pytest -q tests/test_execution_feedback.py`. Reimport creates zero duplicates. Only an exact PR and SHA can influence the recorded harness pair.

### storage: Recover memory from PostgreSQL
- owned_paths: factory/postgres_feedback.py, tests/test_postgres_feedback.py
- depends_on: feedback
- status: queued
- contract: [docs/feedback-postgres.md](feedback-postgres.md)
- authorization: offline work only. Promotion requires a supervised integration run against a disposable PostgreSQL database and a verified restore.
- goal: Use the approved RewardStore contract, transaction rollback and project isolation. Exercise concurrent updates and replay in a deterministic fake. Supply a separately marked integration test for an isolated PostgreSQL database and require a verified restore before promotion. No database provisioning or migration. Run python -m pytest -q tests/test_postgres_feedback.py.
- Acceptance: `python -m pytest -q tests/test_postgres_feedback.py`. Two clients update concurrently without losing records. A failed import rolls back and a fresh checkout reads the same counts.

### privacy: Apply project learning preferences
- owned_paths: src/services/learning_access.py, tests/test_privacy.py
- depends_on: storage
- status: blocked
- goal: Enforce disabled and private learning modes with fake identities. Prove disabled mode writes no optional learning data, private mode exports nothing, and cross-project reads and writes fail even with matching event IDs. Run python -m pytest -q tests/test_privacy.py.
- Acceptance: `python -m pytest -q tests/test_privacy.py`. Disabled projects produce no optional learning events. Private lessons cannot be retrieved from another project.

### checkpoint: Resume an interrupted approval
- owned_paths: src/workflows/incident.py, tests/test_checkpoint.py
- depends_on: delegate, storage
- status: blocked
- goal: Use a simulated LangGraph checkpoint store and fake external executor. Test restart after dispatch, before acknowledgement and after approval expiry. Reconcile known jobs and never reuse an expired grant or create a second job. Run python -m pytest -q tests/test_checkpoint.py.
- Acceptance: `python -m pytest -q tests/test_checkpoint.py`. A process kill after dispatch causes no duplicate execution or inherited expired grant.

### lookup: Retrieve project-specific lessons
- owned_paths: src/services/retrieval.py, tests/test_lookup.py
- depends_on: privacy
- status: blocked
- goal: Retrieve authorized project lessons with source, applicability and expiry. Verify path ranking, unavailable embeddings, withdrawal and cross-project denial even with an exact vector match. Exercise only local fixtures. Run python -m pytest -q tests/test_lookup.py.
- Acceptance: `python -m pytest -q tests/test_lookup.py`. A relevant deployment gets the expected lessons. A different project gets none even on an exact semantic match.

### recovery: Verify recovery and require a resume decision
- owned_paths: src/services/recovery.py, tests/test_recovery.py
- depends_on: view, checkpoint, lookup, runner
- status: blocked
- goal: Combine replayed release history, access checks, lessons and checkpoints in a read-only rehearsal. Prove HOLD through interruption and partial recovery. Only a fresh verified changed revision plus user-journey evidence permits REVIEW_READY. Never authorize or resume production. Run python -m pytest -q tests/test_recovery.py.
- Acceptance: `python -m pytest -q tests/test_recovery.py`. A correct hold persists through interruption. Fresh evidence permits a separate authorized reviewer to consider resumption.
