# Approval policy and self-heal

HavCon plans a concrete fix for every incident it detects (see [failure catalog](failure-catalog.md)).
On the watcher path, every fix is a **proposal for a GitOps pull request**. Nothing is applied
to the cluster by HavCon itself, in any mode.

## Watcher path

```text
watcher (read-only)  -> deterministic issue detection
                     -> proposal queued + posted for review
human approval       -> HavCon opens a PR against the existing GitOps repo
reviewed merge       -> the GitOps reconciler (Argo CD) deploys the change
```

- **Detection is deterministic.** The watcher classifies issues from observed cluster state
  using fixed rules from the failure catalog, and the proposed change is chosen by deterministic
  code. A model only drafts the incident report; it never decides whether an issue exists,
  never chooses or authorizes a change.
- **Approval only opens a PR.** A human **Approve** opens a pull request in the existing GitOps
  repository. It does not merge, apply, or deploy anything.
- **Deployment happens through review.** The change reaches the cluster only after the PR is
  reviewed and merged, and the reconciler syncs it.
- **The initial outcome is "verification pending".** When the proposal is queued, before any
  approver acts or a PR is opened, the incident is recorded as verification pending, not as
  fixed. Resolution is confirmed only from later observed state.
- **No direct cluster writes from the watcher.** The watcher never patches a workload through the
  Kubernetes API and never commits or pushes to a GitOps checkout, in any mode.

The manifest to change is `GITHUB_ENV_DIR/GITHUB_MANIFEST_PATH` in the GitOps repo (default
`{workload}/deployment.yaml`, e.g. `envs/dev/public-gists-parser/deployment.yaml`). The change is
merged into the Deployment's container with ruamel.yaml: comments, key order and list indentation
are kept, so the PR diff is only the changed lines.

Not implemented: auto-merging a PR, kustomize `images:` overrides (the manifest must carry the
field being changed), Helm values files.

## Scoped controls

These still limit what the watcher will propose:

- namespaces in `HAVCON_PROTECTED_NAMESPACES` (default `kube-system`, `kube-public`,
  `kube-node-lease`, `argocd`, `havcon`, `local-path-storage`) are excluded;
- `WATCHER_COOLDOWN_SECONDS` limits repeat proposals for the same workload.

Every proposal, approval, and opened PR writes an audit row.

## Legacy flags

The following settings are kept for compatibility only. They do not enable direct cluster
patches or Git pushes from the watcher:

| Setting | Status |
|:--|:--|
| `HAVCON_PROD` | Legacy. The watcher uses the approval + GitOps PR flow regardless of its value. The watcher no longer writes a startup `approval_mode` log/audit row. |
| `HAVCON_GITOPS_PUSH` | Legacy. Accepted but ignored by the watcher; it never commits or pushes. |
| `HAVCON_AUTOHEAL_MAX_PER_HOUR` | Legacy. There is no auto-apply on the watcher path. |

## Dry-run

Without `SLACK_BOT_TOKEN` (or with `HAVCON_DRY_RUN=1`) the Slack message is printed. Without
`GITHUB_TOKEN`/`GITHUB_REPO` (or with `HAVCON_DRY_RUN=1`) the PR is rendered as a diff against
`HAVCON_GITOPS_LOCAL_DIR` and the patched file is written next to it as `<file>.proposed`. Nothing
is committed or pushed.

## RBAC

The shipped `rbac-readonly.yaml` is read-only, and the watcher needs nothing more. Do not grant
`patch` on workloads to HavCon; changes land through the reviewed GitOps PR.
