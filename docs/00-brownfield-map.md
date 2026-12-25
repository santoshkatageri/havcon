# 00 · Current state and migration inventory

This baseline uses local Havcon main at 6e45fae and the recorded parser release. Refresh remote heads, environments, account ownership and open reviews at kickoff. Never reset a user's checkout to match this snapshot.

## Evidence and limitations

| Area | Observed evidence | Next action |
|---|---|---|
| Havcon core | Python factory under factory/, FastAPI Slack gateway in src/api/slack_webhook.py, watcher under src/workflows/, agents and real and simulated providers. | Preserve offline behavior. Trace each external mutation to a replacement operations contract. |
| Terraform policy | [Draft PR 17](https://github.com/santoshkatageri/havcon/pull/17), local 6782a56. The independent review found wrappers and reusable workflows can bypass static scanning. | Keep the blocker. Require authorization at execution time and independent evidence before enabling writes. |
| Learning | Local branch feat/execution-feedback at e306ba2 imported 32 attempts, 29 successful and 3 failed, with zero new records on replay. All three relevant lessons reached a deployment prompt. | Reconcile with main, complete independent review and test on new history. The local file is a migration source. |
| Database | A PostgreSQL planning worktree starts at e306ba2. No production migration or hosted RL database was demonstrated. | Inspect for unfinished work, then rehearse on an isolated database. |
| Operations | ship-boring-ops at the inspected 8528b2b has local Argo CD bootstrap, K3s roles and environment examples. Existing prod ingress contains a placeholder. | Validate remote state and stage a new reference environment. Do not apply example production values. |
| Production API | [Parser PR 6](https://github.com/santoshkatageri/public-gists-parser/pull/6) narrowed the release role. [Run 50605030891, attempt 3](https://github.com/santoshkatageri/public-gists-parser/actions/runs/50605030891/attempts/3) reconciled without changes. | Retain the endpoint and pinned image. Demonstrate update and rollback on a sandbox service. |
| Game studio | The deferred plan is on local docs/aws-game-pilot at 9402d06. | Carry it forward after stabilization. No overnight scheduling. |

The previous release used CLI gates plus operator coordination. The original documentation PR preceded independent review. The first service was bootstrapped by an explicitly approved administrator. A one-time reviewer exception applied to the final IAM repair. These are historical exceptions, not standing authorization.

## Entrypoints and characterization

From a prepared Havcon Python environment, run the commands below on isolated fixtures. Existing deployment workflows, untrusted hooks and external tools must not be invoked by the offline suite.

- Core tests use `python -B -m pytest -q -p no:cacheprovider`. List skips and excluded integration tests separately. Use `python -m src.demo` with simulated dependencies only.
- The current gate uses `python -m factory.cli verify-ship-gate <slice>`. Factory runs use `python -m factory.cli run --help` to check the selected branch's arguments. Verify registry lock, claimed paths, checkout and verdict commit.
- On the feedback branch only, `python -m factory.cli --base-dir /path/to/product rl-report` refreshes enabled GitHub history. Stub that network call for tests. Inspect the existing memory before modifying it.
- Parser tests use `python -m pytest -q tests`. The API starts with `python -m uvicorn app.main:app --port 8080`. Preserve /_health and /{username}. Use mock GitHub responses in CI.
- Confirm a supported lint and type-check command for each repository during baseline review. The parser’s earlier instructions still have placeholders. Do not report unconfigured checks as passing.

In the inspected 50-commit history, src/config.py, manifests/base/config.yaml and src/providers/real.py were frequent change sites. Watch environment-based global configuration, synchronous cloud calls, retries writing duplicate proposals, untrusted provider text entering prompts, and non-atomic state handoffs. Place characterization tests around parser HTTP responses, approval signatures, policy decisions, retry identity and workflow side effects before moving any asset.

## Change ownership without outages

1. Inventory Havcon’s config/, scripts/, manifests/, pipeline definitions, skill instructions, blueprints and executable factory behavior. Classify code as product logic, a versioned interface, or operations. Repeat for the parser’s deploy/ and workflows.
2. Record current consumers, identities, state addresses, credentials references, rollback owner and live revision. Redact values. Define an interface for each external operation before migration.
3. Publish versioned shared modules and workflows in ship-boring-ops. Put environment values and application-specific desired state in a project operations repo when isolation requires it. Service repositories own source and tests. Enforce one active writer.
4. Run the replacement in read-only comparison mode. Validate plan equivalence, state locking and identity claims. For Terraform preserve resource addresses, export a protected backup, freeze the old writer and require a zero-replacement plan. Update workflow identity conditions before cutting over.
5. Switch one low-risk project. Compare its revision, probes and state before retiring the old path. If the release fails, stop the new writer, reconcile state and restore the last trusted workflow. Never run both writers concurrently.

The current single-repository factory is a transitional seam. The first release must keep existing workflows operational while replacing direct actions with requests to approved executors.
