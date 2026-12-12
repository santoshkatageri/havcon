# Architecture review: where HavCon stands and what to change

Status: **proposal, nothing implemented.** Reviewed at `main` = `4b40f97` (2026-12-12). Every statement
about current behaviour cites the file it comes from. Latency figures (91 to 304 s) are from the
owner's live kind runs and are not reproduced here.

## 1. What runs today

```text
CronJob (*/5, --once)            src/workflows/watcher.py
  scan_once(): list all pods, pick one reason per workload      (src/diagnosis.py)
  filter_new_incidents(): skip workloads with a proposal_created audit row inside the cooldown
  per incident:
    handle_pod_crash_event()     src/workflows/crash_triage.py
      graph.ainvoke(...)         LangGraph: supervisor -> devops_agent / finops_agent -> ... -> synthesize
      _plan() -> Remediation     src/remediation.py   (deterministic, reads live cluster state)
      enqueue proposal (pgmq) + audit row "proposal_created"
    try_auto_heal()              src/autoheal.py      (policy gate, rate limit, Argo CD check)
      direct container patch     or git commit+push for an Argo CD app
    post_proposal() to Slack     src/notify.py
Human path (HAVCON_PROD=1): Slack Approve -> claim_proposal -> GitHub PR   (src/api/slack_webhook.py, github_pr.py)
```

Pieces that already work well and should be kept:

- **The fix is not produced by the LLM.** `_plan` builds a change set from cluster state
  (`src/remediation.py`); the LLM output (`analysis`) only appears in Slack and the PR body. A
  prompt-injected log line therefore cannot change what gets applied. This is the best property of
  the design and should become an explicit, tested invariant.
- Change sets are narrow (one container, a fixed set of fields), capped (`HAVCON_MAX_MEMORY_LIMIT_MIB`),
  restricted to the immediately previous revision within a rollout window, and applied with a
  `resourceVersion` test op (`apply_container_patch` in `src/providers/real.py`).
- Proposal claim/release/archive in the store makes approvals idempotent; every action writes `audit_logs`.
- Provider seams (`ClusterProvider`, `CostProvider`, LLM profiles) keep offline mode working.

## 2. Weak points (verified against the code)

| # | Weakness | Evidence | Consequence |
|:--|:--|:--|:--|
| W1 | **The LLM sits on the critical path of a fix that does not need it.** `try_auto_heal` runs only after `graph.ainvoke` returns. | `watcher.py` (`handle_pod_crash_event` then `try_auto_heal`); `crash_triage.py` plans after the graph | Healing time is dominated by model latency, matching the observed 91 to 304 s |
| W2 | **Many sequential model calls for a fixed pipeline.** The supervisor is an LLM router (up to `max_iterations=4` calls) choosing between two workers, each a ReAct agent with tools, then a synthesis call. For a crash incident both workers always run. | `src/agents/supervisor.py` | Inference, not measured: roughly 6 to 10+ sequential calls per incident. The routing step makes no real decision |
| W3 | **Reports overreach.** The analysis is written before the action and never sees the plan or the outcome. The DevOps prompt asks for "a concrete declarative YAML patch recommendation" and the synthesis prompt asks for a "Safe Next Action", so the text can propose a GitOps PR after the Deployment was already patched. Free text is also posted as-is into the Slack message and the PR body. | `devops_agent.py`, `supervisor.py` `synthesize_node`, `crash_triage.py` `build_approval_slack_blocks`, `github_pr.py` | Contradictory or invented details next to a correct, deterministic summary |
| W4 | **Agent tools are not namespace-scoped on `main`.** Everything the tools return is sent to the LLM provider. A scoped version exists on branch `claude/scope-agent-tools` (not merged when this was written). | `src/providers/tools.py`, `src/mcp_client.py` | Data from unrelated namespaces can leave the cluster. Log text is also untrusted input to the model |
| W5 | **Detect, decide and act are one function.** `run_watcher_once` does scan, triage, plan, heal and notify inline; reasons are strings; `build_remediation` is an `if` chain. | `watcher.py`, `remediation.py` | Adding failure types means editing several files. The catalog's "planned" rows (`docs/failure-catalog.md`) have no extension point |
| W6 | **No verify step.** After an auto-apply the code writes `auto_applied` and archives the proposal. Nothing checks that the workload became healthy, and nothing reverts a patch that made it worse. | `autoheal.py` | A bad auto-fix is found only by the next watcher run, and then the 1-per-hour limit sends it to a human |
| W7 | **Approval policy is one process-wide flag.** Unset means auto-approve. This was a deliberate owner decision and is not re-opened here; the limitation is granularity: there is no per-namespace override other than the protected list. | `policy.py`, `config.py` | A mixed cluster cannot mark one namespace as needing approval |
| W8 | **Slack chat path blocks on the whole graph.** `slack_events` awaits `_run_graph_for_text` before returning, and builds MCP tools and a graph per message. | `slack_webhook.py` | Slack expects an ack within 3 s; retries are ignored via `X-Slack-Retry-Num`, but the ack is still late |
| W9 | **Detection is polling at 5-minute granularity**, one fresh process per run (fresh MCP client and graph each time). | `manifests/base/watcher-cronjob.yaml`, `mcp_client.py` | Up to 5 minutes before anything starts, even with a fast fix path |
| W10 | **Docs contradict the code.** "It never writes to a cluster API" (`ARCHITECTURE_CURRENT.md:13`, `ARCHITECTURE.md:302`) and "The cluster service account stays read-only" (`ROADMAP.md:14`) are false in auto mode, which patches Deployments (`docs/self-heal.md` says so). `ARCHITECTURE_CURRENT.md` also describes an 11-service target (identity, registry, NoSQL projection, mTLS) beside a code base of about 2,900 lines, and `ROADMAP.md` still says dedupe is in-process. | files cited | For a CNCF review this is the most visible problem, and the cheapest to fix |

## 3. Options

### A. Keep the graph, tighten it
Merge scoping (PR 7), reword the prompts, feed the plan into the synthesis call.
- Pros: smallest change; no behaviour change for the fix path.
- Cons: W1, W2, W5, W6 remain; healing is still model-bound.

### B. Act first, explain after (recommended)
Split the incident path into stages and take the model off the critical path:

1. **Detect** (unchanged): `scan_once`, dedupe.
2. **Decide**: `build_remediation` + `policy.auto_apply_allowed`, no model call.
3. **Act**: apply or queue for approval, audit.
4. **Verify** (new): wait for the rollout, check the workload is healthy; on failure revert to the
   previous spec and escalate to human approval.
5. **Explain**: one model call, no tools, no agents. Input is an evidence bundle collected
   deterministically for this workload only (pod status, last events, log tail) plus the plan and the
   outcome of steps 2 to 4. Output is a short diagnosis that is posted as a follow-up message, not part
   of the apply path.

For incidents with no automatic fix (`kind == "manual"`), the same single model call is the diagnosis.
The supervisor router and the FinOps ReAct agent leave the incident path; the cost impact already in
the proposal comes from `Remediation.monthly_cost_delta_usd`.

- Pros: healing time becomes API-call time, not model time (expectation to measure, not a measured
  number); W1, W2, W3, W4 (no tools means no namespace escape, only the evidence bundle leaves the
  cluster), W6 are addressed together; the report can no longer contradict the action because it is
  generated from it; the LangGraph dependency becomes optional.
- Cons: a behaviour change in the Slack message order (action first, explanation after); loses the
  free-form multi-tool investigation that the ReAct agents allowed. The Slack "ask a question" path
  either keeps a scoped, read-only graph or is dropped (owner decision).

### C. Full pluggable pipeline
B plus `Detector`, `Remediator` and `Verifier` protocols with a registry, an `Incident` object, and a
watch stream replacing the CronJob.
- Pros: matches the coverage-catalog goal and the roadmap (IC-1 to IC-6).
- Cons: largest change; risks building abstractions before there are three real remediators. Better
  reached incrementally from B.

### D. Remove the agent framework
Deterministic pipeline plus a plain provider call for the explanation.
- Pros: smallest dependency surface for a CNCF review.
- Cons: removes the part of the project that makes it an "agent"; B already gets most of the benefit
  while leaving the choice open.

## 4. Recommendation

Do **B**, then grow into **C** one remediator at a time:

1. **Docs first (W10).** Correct the read-only claims and mark `ARCHITECTURE_CURRENT.md`'s multi-service
   section as a target, not the current state. Docs only.
2. **Act-first pipeline (W1, W2, W3).** Move `try_auto_heal` before any model call; replace the graph
   on the incident path with one no-tools explanation call that receives the plan and outcome.
3. **Verify and revert (W6)** for auto-applied fixes.
4. **Scoping (W4):** fold the namespace filter into the evidence collector, and merge PR 7's wrapper
   only if the chat path keeps its tools.
5. **Extension points (W5)** when the second new failure type from the catalog is added, not before.

Invariants to encode as tests, since they are what a reviewer will ask about:

- No model output ever reaches the cluster or the GitOps repo except as text.
- The model receives data only from namespaces HavCon may act on.
- A fix is applied only if it is a `Remediation` produced by code and allowed by `policy`.
- Every apply is followed by a verify result in `audit_logs`.

## 5. Decisions needed from the owner

1. Approve B as the direction (and the order in section 4)?
2. Keep a scoped, read-only chat path in Slack, or drop it and keep only the incident report?
3. Verify and revert in scope for the first implementation PR, or separate?
4. Per-namespace approval override (W7): wanted now, or leave the single flag?
5. Should the docs correction (step 1) ship as its own PR first? (Recommended.)

Nothing here changes code. Implementation starts only after these are answered.
