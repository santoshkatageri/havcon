# Approval policy and self-heal

HavCon plans a concrete fix for every incident (see [failure catalog](failure-catalog.md)). Who
may apply it, and how, depends on one flag.

## `HAVCON_PROD`

| `HAVCON_PROD` | Mode | What happens to a fix |
|:--|:--|:--|
| `1` | human approval | Queued in pgmq, posted to Slack, applied only after **Approve** opens a GitOps PR |
| anything else, **including unset** | auto-approve | Applied immediately, no human |

**A production deployment that forgets the flag auto-applies fixes.** To make that visible,
every process logs the active mode at startup (a `WARNING` in auto mode) and writes an
`approval_mode` audit row. The `prod` and `prod-dr` overlays set `HAVCON_PROD=1`; a test
(`test_only_production_overlays_require_approval`) keeps it that way.

Auto-apply is also refused for:

- namespaces in `HAVCON_PROTECTED_NAMESPACES` (default `kube-system`, `kube-public`,
  `kube-node-lease`, `argocd`, `havcon`, `local-path-storage`);
- a workload that already had an auto-apply within the last hour (`HAVCON_AUTOHEAL_MAX_PER_HOUR`,
  default 1); the proposal then waits for a human.

Every auto-apply writes an `auto_applied` audit row (who, what, via which path) and, later, an `incident_outcome` row.

## After a fix is applied: verify, revert, record, report

```text
act      the fix is decided by code (src/remediation.py) and applied or queued; no model is called
verify   auto-applied fixes only: wait up to HAVCON_VERIFY_WAIT_SECONDS (default 600) for a NEW rollout
         (Deployment generation moved on) that is complete, with every pod Running, ready and free of a
         failure reason, and that stays so with no new container restarts for HAVCON_VERIFY_STABLE_SECONDS
         (default 60). A pod that is merely Running between crashes does not count, and neither does a
         container without a readiness probe that is "ready" only until it runs out of memory.
revert   not healthy in time and the fix was a direct patch: patch back the exact previous values
         (src/remediation.py:inverse_changes). A GitOps commit is not reverted automatically.
record   one audit row `incident_outcome` per incident: type, remediator + version, redacted plan, path
         (auto | gitops | approval | manual), verify result (healthy | unhealthy_reverted |
         unhealthy_revert_failed | unhealthy_not_reverted | not_verified | not_applicable),
         time to healthy, human action (`pending` on the approval path; the answer is the later
         approved/rejected row with the same thread_id)
report   one LLM call with no tools. Input: this workload's pod status, warning events and log tail, plus
         the plan and the outcome. Output is posted as a Slack thread reply and is never parsed into an
         action. No LLM configured, or the call fails or times out (HAVCON_REPORT_TIMEOUT_SECONDS): a
         deterministic report is posted instead.
```

`HAVCON_VERIFY_WAIT_SECONDS=0` skips verification and records `not_verified`. Verification blocks the
watcher run, so the CronJob deadline is 900 s and detection is paused (concurrencyPolicy `Forbid`) while a
fix is being verified. Secrets: env values and command/args are masked in audit rows, the Slack YAML and
the model input, and secret-shaped strings in logs and model output are masked on a best-effort basis
(`src/redact.py`); this is not a complete data-loss-prevention layer.

## How a fix lands

```text
workload managed by Argo CD?  (tracking-id annotation / instance label)
  no  -> direct API patch of the container (auto mode)
  yes -> a direct patch would be reverted by Argo self-heal, so:
           HAVCON_GITOPS_PUSH=1  commit + push to the GitOps checkout (HAVCON_GITOPS_LOCAL_DIR);
                                 Argo syncs the commit
           otherwise             not applied; a human approves and HavCon opens a GitHub PR
prod (HAVCON_PROD=1): always a PR on approval, never a direct apply
```

The manifest to patch is `GITHUB_ENV_DIR/GITHUB_MANIFEST_PATH` in the GitOps repo (default
`{workload}/deployment.yaml`, e.g. `envs/dev/public-gists-parser/deployment.yaml`). The patch is
merged into the Deployment's container with ruamel.yaml: comments, key order and list
indentation are kept, so the PR diff is only the changed lines.

Not implemented: auto-merging a GitHub PR, kustomize `images:` overrides (the manifest must carry
the field being changed), Helm values files.

## Dry-run

Without `SLACK_BOT_TOKEN` (or with `HAVCON_DRY_RUN=1`) the Slack message is printed. Without
`GITHUB_TOKEN`/`GITHUB_REPO` (or with `HAVCON_DRY_RUN=1`) the PR is rendered as a diff against
`HAVCON_GITOPS_LOCAL_DIR` and the patched file is written next to it as `<file>.proposed`.

## Auto-heal RBAC

The shipped `rbac-readonly.yaml` is read-only. Direct auto-apply needs `patch` on `deployments`
in the namespaces you allow; grant it with a namespaced `Role` in non-production clusters only.
