# Sleepytoken · Havcon development runbook

**State: planning only.** No builds, automatic schedule, spend or release have been authorized by this document. The source queue is [04-slices.md](04-slices.md). The first proposed batch contains only `replay`. The initial output is a tested local feature branch for review.

## Havcon must follow its own rules

Havcon is the governed product for this queue. Use the trusted factory, AGENTS.md and skills from the reviewed base revision. A candidate branch cannot authorize itself, replace its own reviewer, relax its checks or change its queue. Keep governance changes in separate reviews. The same rules apply to fixes, retries and changes to the factory itself.

Claude Code builds development slices. Codex CLI reviews independently in read-only mode. The local launcher selects this pair for the entire invocation. Confirm authentication and quota first. The installed Codex builder rejects the old `--full-auto` flag. Never reverse roles silently or substitute a static scan for independent review.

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

**Claim reconciliation.** View merged in PR #35 at `0ad1056444fe26e0356f8ee4fe92e2f21696a650`. Verified local state: `feat/execution-feedback` and `feat/postgres-feedback` both point to `e306ba2` and are clean. That commit contains the feedback candidate work, not a PostgreSQL implementation. Retire only the duplicate local `postgres-feedback` claim and preserve both branches and worktrees. Claude Code will reuse the exact `e306ba2` feedback candidate under a fresh scoped claim for `feedback`. `storage` remains blocked until feedback is merged, a reviewed database contract exists and a supervised restore is proven. `privacy`, `checkpoint`, `lookup` and `recovery` remain blocked by their dependencies. If a slice is already implemented, verify its acceptance evidence and merged commit instead of reimplementing it.

## Release and cost controls

- After Stage 0 and explicit approval, merge a reviewed change setting only `replay` to `queued`. Confirm the local base and fetched origin/main match. Use the workspace launcher `./sleepytoken` without arguments. Expect exactly one eligible slice from the merged plan. Draft previews cannot authorize execution.
- Verify both subscription accounts and isolated credentials before the supervised first run. Start with `./sleepytoken --run`. Claude Code uses its subscription quota, including the five-hour usage window. Confirm each harness uses its own signed-in subscription. Claude’s five-hour quota and Codex’s own limits are enforced separately by the providers. Stop on quota exhaustion, unknown billing mode or any switch to API billing. Dry-run still invokes the harnesses and commits locally before the shipping gate.
- Keep one slice eligible. Stop on the first failed outcome, missing evidence or uncertain costs. Preserve existing claims. Never bypass selection with a direct single-slice run. Keep privileged operations blocked while enforcement gaps remain.

For the explicitly authorized Codex-led batches, implement in the registered worktree and use a fresh read-only subagent for independent RTIE. Treat this pairing as a scoped exception to the different-harness rule. Keep each feature in a separate PR.

## Required gates for every Havcon change

| Stage | Required proof before advancing |
|---|---|
| 0 · Align | Merge reviewed docs 00–04 first. Characterize the existing behavior before wrapping it. Release only an explicitly approved slice. |
| 1 · Isolate | Fetch origin, check open PRs, verify the approved base SHA, and use the factory’s locked registry to claim disjoint paths in one worktree from origin/main. Keep main read-only. |
| 2 · Build | Follow docs/03, delegate search and test writing when supported, stay inside owned paths and pin dependencies. Keep operational automation in the approved ops repository. |
| 3 · Prove | Capture failing and passing evidence, diff stats and whitespace checks, lint, type checks, offline unit and mocked integration tests. Include headless Playwright proof for UI or API changes. Save logs under `.havcon-worktrees/havcon/.evidence/<slice>/`. Missing proof holds promotion. |
| 4 · Enforce | A different harness reviews only the diff, registry entry, architecture, program design and evidence. Check GitOps, scope, security, tenant isolation, falsifiable tests and token hygiene. Prove mutations fail. Record the verdict against HEAD under lock. Escalate after two unsuccessful rounds. |
| 5 · Ship | Require a clean worktree and independent PASS for the exact commit before opening or updating one focused PR. Run `python -m factory.cli verify-ship-gate replay` for the first slice. Include an Evidence section and verify required CI. No automatic merges. |
| 6 · Operate | Verify the intended revision, identity and user journey. A failed check holds rollout and opens a separate governed remediation. Keep live changes behind human approval and GitOps. |
| 7 · Learn | Record verified outcomes, retries, missing costs and scoped lessons under the customer policy. Confirm merge before resolving the claim or releasing successors. Learning cannot authorize changes. |

At baseline 6e45fae the built-in test command and ship check cover only part of this table. The operator must inspect the complete evidence and reviewer identity. If the slice changes the running factory or gate, verify from the trusted base outside the candidate checkout. Never treat a local verified status alone as permission to publish.
