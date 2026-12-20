# Sleepytoken · Havcon development runbook

**State: planning only.** No builds, automatic schedule, spend or release have been authorized by this document. The source queue is [04-slices.md](04-slices.md). The first proposed batch contains only `replay`. The initial output is a tested local feature branch for review.

## Division of work

Claude Code owns the implementation and offline regression tests for each released slice. Codex CLI independently reviews the committed diff in read-only mode. The Havcon factory claims a worktree, commits, tests, records the review verdict against the commit and checks its shipping gate. A human decides whether to publish, merge and release the next item. No self-review or silent provider substitution.

This plan was checked against Havcon main at `6e45fae`. The local project launcher selects Claude Code and Codex CLI for the whole invocation. Its reverse pairing is outside this plan. The installed Codex CLI rejects the builder's older `--full-auto` flag. Codex's read-only review syntax is supported. Verify both accounts and quotas before each run. Authentication alone does not prove usable quota.

## Release order

Each row is a separate proposed invocation. Only a completed and merged prerequisite counts. A local verified branch is still pending review. The last column is the operator's check before proceeding. The order deliberately keeps work that overlaps the existing PostgreSQL effort until later.

| Order | Slice | Requires | Verify before advancing |
|---|---|---|---|
| 1 | replay | Stage 0 | Four attempts survive replay. Altering the deduplication key breaks the test. |
| 2 | evidence | replay | Forged or conflicting observations cannot overwrite accepted evidence. |
| 3 | decision | evidence | A healthy endpoint cannot mask deployment failure. The evaluator cannot approve. |
| 4 | grant | decision | Changed bytes, stale approval, reuse and self-approval fail. |
| 5 | timeline | decision | Cross-project API reads fail. Preserve all attempts. |
| 6 | runner | grant | Revocation and reviewer exhaustion stop a simulated task. |
| 7 | delegate | grant | Only the fake adapter runs. Lost acknowledgements create no duplicate job. |
| 8 | view | timeline | Inspect read-only evidence in the browser. No release controls or real endpoint. |
| 9 | feedback | replay and claim reconciliation | Review existing branch e306ba2. Reuse accepted work and confirm exact PR and commit attribution. |
| 10 | storage | feedback and database contract | Verify rollback and concurrent updates against an isolated database in a separate supervised session. |
| 11 | privacy | storage | Tenant and project boundaries hold even when record IDs match. |
| 12 | checkpoint | delegate, storage | Resume once after a crash and reject expired grants. |
| 13 | lookup | privacy | Scoped lessons are relevant. Revoked and unrelated records stay invisible. |
| 14 | recovery | view, checkpoint, lookup, runner | Replay the incident end to end. Only a person can authorize resumption. |

**Worktree hold.** The active `postgres-feedback` claim owns `factory/cli.py`, `factory/postgres_feedback.py` and `tests/test_postgres_feedback.py`, among other files. The direct conflicts are `feedback` and `storage`. The dependent holds are `privacy`, `checkpoint`, `lookup` and `recovery`. Preserve the claim. Compare the existing branches and reconcile with the owner before changing these statuses. If a slice is already implemented, verify its acceptance evidence and merged commit instead of reimplementing it.

## Before releasing replay

1. Review and merge the Stage 0 documents, runbook and replay cases into Havcon main through the normal review process. This is a documentation branch. It must not start implementation.
2. After explicit approval, submit a plan change setting only the status under `### replay:` from `blocked` to `queued`. Leave the other thirteen blocked. Merge the reviewed plan and verify that the checkout, local main and fetched origin/main agree. Preserve local changes.
3. Use the project launcher with no arguments from the ChatGPT project workspace. Confirm its path points to the Havcon checkout's `docs/04-slices.md`, the only eligible name is `replay`, and no existing branch or active claim conflicts. With no live file it reads the draft for preview only.
4. Confirm Claude availability, independent Codex review, credentials isolation, a clean execution environment, the test interpreter and an operator-approved budget. Validate CI and mutable infrastructure protections separately. Unresolved static-policy bypasses keep privileged work excluded.

## Run boundaries

- `./sleepytoken` is the read-only readiness check. Only after the above gates, the manual execution form is `./sleepytoken --run <positive-USD-budget>`. Replace the placeholder with an explicitly approved amount. No amount is preselected.
- The launcher uses `overnight --dry-run`. It invokes models, writes files, creates commits and records local outcomes. It stops before the factory push and PR steps. It does not sandbox arbitrary model actions. Use an isolated environment with no production credentials. Avoid direct `factory.cli run` because it bypasses overnight queue eligibility.
- The runner snapshots its queue once. Disjoint queued slices can all run sequentially. Release only one at a time. Use no conflicting parallel worktree and never mark a dependency done merely to unlock the next item.
- The launcher halts on the first failed outcome. Havcon permits at most two review rounds for a slice. Stop on missing verdict, unavailable reviewer, changed HEAD, out-of-scope diff, missing required evidence, authentication issues or ambiguous costs. Preserve the worktree for inspection. Do not clear claims automatically.
- The budget is a threshold checked between slices. Only provider-reported cost is counted. Missing usage may appear as zero. One slice can exceed the threshold. Use provider-side spending limits and keep the first run supervised. Do not schedule unattended execution until limits are independently verified.

## Evidence and handoff

Record the slice ID, base and head commits, paths, diff size, builder and reviewer, offline tests, negative test, gate verdict, elapsed time, reported cost, missing usage, outcome and next owner. Store evidence outside the source tree. Never archive credentials, full prompts or raw customer logs.

In the slice worktree inspect `git diff --stat origin/main...HEAD`, `git diff --check origin/main...HEAD`, the named slice test, and the default suite. Run configured lint, typing and supervised browser checks where required. Mark excluded integration tests explicitly. From the Havcon base verify `python -m factory.cli verify-ship-gate replay` for the first slice. A failed or dirty gate stops publication. Retain the existing escalation rules.

For the next cycle, reconcile the merged registry history or record a reviewed `done` status, then queue one successor in a reviewed change. The factory does not promote blocked slices itself. Infrastructure operations, the AWS game pilot, customer data migration, remote releases and policy edits remain separate workstreams.
