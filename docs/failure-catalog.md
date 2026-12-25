# Failure catalog

Status key: **verified** = exercised on a real kind cluster (see the chaos runbook in
ship-boring-ops); **unit-tested** = covered by pytest only; **planned** = not implemented.

| Failure | Detect | Fix HavCon plans | Status |
|:--|:--|:--|:--|
| OOMKilled | container reason `OOMKilled` (also when shown as CrashLoopBackOff) | raise memory limit to max(2x, +256Mi), 64Mi steps, capped at `HAVCON_MAX_MEMORY_LIMIT_MIB` | **verified** (approval path, diff, apply, recovery) |
| CrashLoopBackOff after a bad rollout (bad config/env/command) | `CrashLoopBackOff`, or `Error` exit with 2+ restarts | roll the container back to the previous revision's image/command/args/env | **verified** (auto mode) |
| ImagePullBackOff / ErrImagePull | waiting reason | roll back to the previous revision | **verified** (auto mode, and through git for an Argo CD app) |
| CreateContainerConfigError (missing ConfigMap/Secret ref) | waiting reason | roll back to the previous revision | **verified** (ConfigMap case, auto mode) |
| Unschedulable, requests above node capacity | pod `Pending` with `PodScheduled=False/Unschedulable` and a `FailedScheduling` "Insufficient cpu/memory" event | lower the request to a quarter of the largest node (64Mi steps) | **verified** |
| Readiness probe failing | Running, not Ready, older than 3 minutes | none, reported only | detection **verified** |
| Bad release on an Argo CD app | as above | commit the rollback to the GitOps repo; Argo syncs | **verified** (manual bad-tag commit on a test branch) |
| Random pod kills (kube-monkey) | not an incident: the Deployment replaces the pod in seconds | none | **verified**: kube-monkey killed a pod, nothing was flagged |
| Crash loop with no earlier revision, OOM at the memory cap, no memory limit | as above | none: needs a human | unit-tested |
| Failing liveness probe | shows up as restarts / CrashLoopBackOff | same as CrashLoopBackOff | unit-tested only through the CrashLoop path |
| Stuck rollout (`ProgressDeadlineExceeded`) | pods show the underlying failure; the Deployment condition is not read | n/a | planned |
| Evicted pods (ephemeral storage) | | | planned |
| HPA at max replicas | | | planned |
| PVC Pending | | | planned |
| Service with no endpoints (selector mismatch) | | | planned |
| Node NotReady, DNS failures, certificate expiry, quota exceeded, NetworkPolicy blocks | | | planned |
| Argo CD Application Degraded / sync failed / OutOfSync drift | | | planned |
| Failing GitHub Actions run on the app repo | | report only | planned |

## Not exercised

Real Slack posting, GitHub API PR/commit creation (unit-tested with mocks only), OpenCost pricing
(the kind run used the simulated cost model and the analysis says so), and HavCon running inside
the cluster.

## With a live LLM

Historical record: run once on a kind cluster (2026-12-12, `qwen/qwen3.8-flash` on an OpenAI-compatible endpoint, watcher
limited to one test namespace). OOMKilled, CrashLoopBackOff, ImagePullBackOff, missing ConfigMap and
Unschedulable each healed, with live model calls in every run. Unschedulable and CrashLoopBackOff were
run once, before two fixes (a crash when the agent asked for logs of a container that never started,
and namespace scoping of the agent's tools); ImagePullBackOff, missing ConfigMap and OOMKilled were
rerun after them.

Known limits seen in those 2026-12-12 runs (not re-measured since):

* A watcher pass takes about 1.5 to 5 minutes with the live model (under 1 second offline), because
  healing waits for the LLM.
* The model's report text can overreach: it suggested a CPU limit or a GitOps PR the fix did not
  involve, and quoted waste figures from the simulated cost model. Treat the applied patch and the
  audit row, not the prose, as the record of what changed.
* Namespace scoping (`HAVCON_WATCH_NAMESPACES`, else all except the protected ones) applies to tool
  calls that take a `namespace` argument. Filtering of cluster-wide pod, deployment and HPA listings
  to in-scope namespaces applies only to the built-in fallback providers. Loaded MCP tools are guarded
  when their input schema declares a `namespace`; MCP tools without that input pass through this
  guard, so their cluster-level exposure depends on the tool. The built-in node inventory
  (`cluster_list_nodes`) and node cost (`cost_node_hourly_cost`) tools take no namespace and, when
  enabled, can still expose cluster-level data. Anything the tools return is sent to the configured LLM provider.
