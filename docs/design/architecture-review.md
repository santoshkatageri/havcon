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
| W11 | **Secrets can reach Slack, the audit log and PRs.** A rollback change set includes `env`/`envFrom` of the previous revision (`ROLLBACK_KEYS`), and `changes_as_yaml` prints it into the Slack message; the same dict is stored in the `proposal_created` audit row. Env values are not redacted anywhere. | `remediation.py` (`ROLLBACK_KEYS`, `changes_as_yaml`), `crash_triage.py` | A secret kept in a plain env value is copied to Slack and Postgres. Log tails and events sent to the LLM are not redacted either |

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

### E. Command center and domain agents (the reference diagram, mapped to HavCon)

Reference: a bank chatbot with UI, identity provider, API, a coordinator agent, domain agents each
behind its own MCP server, authorisation, PII redaction, an agent evaluation suite, self-hosted or
third-party LLM, and a session store.

**Honest assessment.** The reference is a request/response assistant: every hop is something a user
asked for, so extra LLM calls cost seconds of waiting, not downtime. HavCon's main job is incident
response, where W1 and W2 show that extra model hops are the problem. So E must not put the
coordinator in front of the incident path. It fits two other places: (1) Slack questions and reports,
(2) the structure of the code, as domain packages. Mapping:

| Reference component | HavCon | Verdict |
|:--|:--|:--|
| UI, API, identity provider | Slack (HMAC-verified, `slack_webhook.py`) today; OIDC only if a web UI is added | Keep Slack; no new UI |
| Coordinator agent | **Command center**: routes Slack questions to a domain, composes reports from domain evidence | Adopt for the chat path only. Not a hop on detect/decide/act |
| Domain agents (DevOps, Cloud, Observability, FinOps) | A domain = read-only evidence gatherer + optional remediator plugins, behind a fixed interface | Adopt as code structure (see below) |
| One MCP server per domain | Kubernetes and OpenCost MCP exist (`manifests/base/mcp-servers.yaml`); in-process providers are the fallback | Adopt per external system, not per agent. Extra servers are extra deployments |
| Authorisation | Flat approver allow-list today (`SLACK_APPROVER_IDS`) | Adopt, see RBAC below |
| PII redaction | None (W11) | Adopt: required before any third-party LLM |
| Agent evaluation suite | Unit tests and offline model only | Adopt as pytest suites, see below |
| Self-hosted / third-party LLM | Provider profiles (`openai-compatible`, `anthropic`); Ollama and vLLM already fit `openai-compatible` per `config/llm-providers.example.yaml` | Adopt with per-role routing, see below |
| Session store | Not needed for incidents (`audit_logs` is the record). Needed only for Slack conversations | Small Postgres table keyed by Slack thread, chat path only |

**Domains and what exists.** DevOps (Kubernetes workloads) and FinOps (OpenCost, simulated or live)
have code. **Observability and Cloud have no code today** (the failure catalog lists them as
planned); each needs a real read-only backend first (for example Prometheus for observability, a cloud
provider API for cloud). Do not add an empty agent for them. Interface sketch, not an existing API:

```text
Domain:       name, evidence(incident|question, scope) -> Evidence   # read-only, namespace/project scoped
              remediators: list[Remediator]                          # optional; each has plan/apply/verify (see B)
CommandCenter: route(question, user) -> Domain   # deterministic (slash command / keyword) first, LLM only if ambiguous
               answer(question, evidence) -> text  # one no-tools model call over redacted evidence
```

**Vector store.** Not needed for the incident path: classification and planning are deterministic.
It would serve (a) runbook and past-incident retrieval to help the explanation or Slack answers,
(b) similar-incident lookup. Docs mention an `incident_memory` table (`ROADMAP.md` DK-5), but **`sql/` contains no such table** today.
pgvector is only installed as an extension by `scripts/setup_postgres.sh`. Compare:

| Option | For | Against |
|:--|:--|:--|
| **pgvector in the existing Postgres** (recommended) | No new service, same backup, RBAC and audit; fine for thousands of incidents/runbook chunks | Less tuning and fewer features than a dedicated engine |
| Dedicated engine (Qdrant, Weaviate, Milvus, Chroma) | Scale, hybrid search, filtering features | A new stateful service to run, secure and document; unjustified at this size. Feature claims not checked against primary docs |
| No vector store, keyword search over runbooks in Postgres (`tsvector`) | Simplest; no embedding provider | Weaker on paraphrase |

Recommendation: start with no retrieval, add pgvector only when there is a corpus (resolved
incidents with outcomes from step 3 of B, plus runbooks). It also needs an embedding model: another
provider setting, local or API. Retrieved text is untrusted prompt input; retrieval may inform an
explanation but never gates or selects an action.

**Local and third-party LLM routing.** Today one profile is selected (`LLM_PROVIDER`). Proposed:
map *roles* to profiles (for example `router`, `explain`, `report`), with a rule by data class:
unredacted evidence goes only to a profile marked `local: true`; a third-party profile receives
redacted evidence only. A role can name a fallback profile. This is config in the existing profile
file plus a small resolver; no new provider code for local models. Whether a given local model is
good enough at structured routing or tool use is **unverified** and must be measured with the eval
suite below before relying on it.

**RBAC, authn, authz.**
- *Authn:* Slack request signature (exists). User identity is the Slack user id; map to roles through
  a config file or an IdP group when OIDC exists (the Dex plan in ship-boring-ops is separate and not
  wired to HavCon).
- *Roles (proposal):* `viewer` (ask questions, read reports), `operator` (viewer + trigger a manual
  scan), `approver` (approve/reject remediations), `admin` (policy and scope). Scope by namespace.
- *Authz is code, not model:* a deterministic check before every tool call, every approval and every
  remediation, using the caller's role and namespace scope. The model never decides permission.
- *Agent identities:* domains run with the least privilege they need. Today the cluster role is
  read-only (`manifests/base/rbac-readonly.yaml`); a remediator that patches gets a namespaced `Role`
  with `patch` on Deployments only, as `docs/self-heal.md` already says.
- *Audit:* `actor` records the user or agent identity and, for chat-triggered work, who asked.
- *MCP-level auth:* the MCP specification defines an authorization mechanism for HTTP transports;
  I did **not** verify its current version or whether the Kubernetes MCP server image pinned here
  supports it. Check before relying on it; in-cluster NetworkPolicy plus the scoped wrapper from
  PR 7 is the fallback.

**Redaction.** One module, applied (1) to evidence before any non-local model call and (2) to model
output before Slack or a PR body. Covers env values and secret-shaped strings (tokens, keys, URLs
with credentials), and masks `env` values in `changes_as_yaml` and audit payloads (fixes W11 for
the human path too). A library such as Microsoft Presidio exists for PII; its fit here is
**unverified**. Kubernetes data is mostly not personal data, so secrets matter more than PII.

**Evaluation suite (plain pytest, runs offline in CI):**
1. Planner goldens: recorded cluster states to expected `Remediation` (partly exists).
2. Faithfulness: every resource name, number and action in a report must appear in the evidence or
   the plan; a deterministic checker rejects reports that do not (targets W3).
3. Injection corpus: hostile text in logs, events and env values; assert the applied change set is
   identical to the clean run.
4. Authz matrix: role x action x namespace table, including denied cases.
5. Routing accuracy: labelled Slack questions to the expected domain, with a recorded or stub model;
   live-model evals are opt-in and not part of CI.

- Pros: matches the owner's target shape; adds the controls a CNCF reviewer will ask about (authz,
  redaction, evals, local-model option); domains give the catalog's "planned" rows a home.
- Cons: the most surface area. Observability and Cloud domains need real backends before they are
  more than names. The coordinator is another model hop on the chat path. Easy to over-build for a
  project of about 2,900 lines.


## 4. Recommendation

Do **B** first. Then adopt the parts of **E** that do not add model hops to the incident path, in
this order, growing into **C** one remediator at a time:

1. **Docs first (W10).** Correct the read-only claims and mark `ARCHITECTURE_CURRENT.md`'s multi-service
   section as a target, not the current state. Docs only.
2. **Act-first pipeline (W1, W2, W3).** Move `try_auto_heal` before any model call; replace the graph
   on the incident path with one no-tools explanation call that receives the plan and outcome.
3. **Redaction and verify/revert (W11, W6).** Redaction module first, since it gates any third-party
   model; verify and revert for auto-applied fixes.
4. **Authz and roles** for Slack users, enforced in code at approval and tool boundaries.
5. **Scoping (W4):** fold the namespace filter into the evidence collector; merge PR 7's wrapper
   only if the chat path keeps its tools.
6. **Domain interface and command center** for chat and reports, introduced when the second domain
   with a real backend (Observability) is added, not before. Same for the vector store: pgvector,
   after there is a corpus.
7. **Eval suites** land with each step above, not at the end.

Invariants to encode as tests, since they are what a reviewer will ask about:

- No model output ever reaches the cluster or the GitOps repo except as text.
- The model receives data only from namespaces HavCon may act on.
- A fix is applied only if it is a `Remediation` produced by code and allowed by `policy`.
- Every apply is followed by a verify result in `audit_logs`.
- Nothing leaves the cluster for a third-party model without passing redaction.
- Permission checks are deterministic code, never a model decision.

## 5. Decisions needed from the owner

1. Approve B as the direction (and the order in section 4)?
2. Keep a scoped, read-only chat path in Slack, or drop it and keep only the incident report?
3. Verify and revert in scope for the first implementation PR, or separate?
4. Per-namespace approval override (W7): wanted now, or leave the single flag?
5. Should the docs correction (step 1) ship as its own PR first? (Recommended.)

Nothing here changes code. Implementation starts only after these are answered.

## 6. v1 target architecture (lean, open source)

The owner's chosen v1 target is the diagram below: two paths and a single Postgres. v2 (section 8) is
the larger diagram, kept as the long-term direction.

![HavCon v1 target architecture](v1-target-architecture.png)

*Image note:* the "Kubernetes Events" box contains a garbled word ("mcnitored"/"mcrdented" in the
render; presumably "monitored"). I could not regenerate the image in this session, so it is committed
as received. Regenerate or correct the text before publishing it outside the repo.

### 6.1 What the diagram says, and how it maps to the code

| Diagram element | Today | Note |
|:--|:--|:--|
| Incident fast path: events/Alertmanager trigger, deterministic runbooks, instant execution, no LLM/RAG | `watcher.py` (5-minute CronJob), `diagnosis.py`, `remediation.py`, `autoheal.py` | Option B makes the fast path real by taking the model out of it |
| Interactive path: Slack, auth/RBAC, redaction, command center, DevOps and FinOps agents | Slack HTTP events with HMAC (`slack_webhook.py`), LangGraph supervisor | Diagram says Socket Mode; HavCon uses HTTP events today. Not evaluated here |
| Resources: offline eval suite, hybrid LLM router, single Postgres (pgvector, full-text, session state), no Redis | LLM profiles, Postgres (`audit_logs`, pgmq) | `resolution_traces` and `verified_runbooks` tables do not exist (`sql/` has neither) |
| Closed loop: Slack feedback and 10-minute health check, verified fixes indexed, failed traces to the eval suite, "Promote to Fast-Path" PR | Nothing implemented | Section 7 details it; the health check is the verify step (W6) |
| Cloud and Observability agents | Deferred (v2) | As in 8.1 |

### 6.2 Constraints on v1 (these override the diagram where they differ)

1. **The fast path calls remediation code directly, not through MCP.** The diagram routes it through the
   DevOps MCP Server. With no model on the path, MCP adds a hop, a process and a trust boundary for no
   benefit. MCP stays on the interactive path, for the agents' read tools.
2. **Graduation is data, not generated code.** A fix an LLM proposed on the interactive path becomes a
   fast-path runbook only as a *declarative runbook* (for example a typed change-set definition
   validated against a schema, the form `Remediation` already uses), submitted as a human-reviewed
   PR with a regression test and an eval golden case. No model-written code runs on the fast path.
   The diagram's "N >= 3 repeated verified fixes" is a **placeholder with no data behind it**; the
   threshold must be chosen from observed volume, and it only nominates a candidate for review.
3. **Retrieved "verified fixes" inform, they never choose.** Retrieval over `verified_runbooks`
   (RAG memory) can enrich reports and suggestions only. It never selects or parameterises an action.
   Production actions stay behind the approval flag (`HAVCON_PROD`, `docs/self-heal.md`); nothing in
   the loop changes that policy.
4. **Event and Alertmanager triggers are new, unverified work.** Today detection is a 5-minute
   CronJob that lists pods. A Kubernetes watch or an Alertmanager webhook needs its own design
   (payload format, deduplication, ordering, authentication). I have not checked Alertmanager's
   webhook format against its documentation. Until then the CronJob stays, and the fast path is
   fast only after detection.
5. **Impersonate-user RBAC needs tight scoping.** Kubernetes user impersonation is a powerful verb:
   granting it broadly lets the agent act as almost anyone. First step: an in-code role map (Slack id
   to role to namespaces), enforced before every tool call and approval (section 4, step 4). Only
   later, if per-user Kubernetes identity is wanted, add impersonation limited by `resourceNames` to
   specific users or groups, with tests that an out-of-scope impersonation is denied and audited. I
   have not verified the exact RBAC syntax for impersonation here.

Also unchanged: the incident path stays deterministic; redaction (W11) precedes any third-party model;
Promptfoo and other named tools are unverified candidates (8.3).

## 7. Learning from feedback ("agent training")

Ask: HavCon should improve its deterministic fixes and resolutions over time.

**Assessment.** "Training" the fix path would mean letting outcomes change what gets applied. That
conflicts with the invariant that code, not a model, decides actions, and it would make behaviour
unreviewable (a CNCF reviewer and an operator both need to say why a fix was applied). So the proposal
is a **human-in-the-loop learning loop**: the system records outcomes and surfaces what is not working;
people change the runbooks through reviewed PRs. Nothing self-modifies.

### 7.1 Loop

```text
incident -> plan -> action -> verify -> outcome record (Postgres)
                                   \-> human feedback in Slack (approve / reject / edit / reason)
outcome records -> report: recurring "manual" cases, reverts, rejects, slow fixes
report -> human picks one -> PR: new or tweaked remediator + regression test + golden case
merged -> next releases are measured against the same metrics
```

### 7.2 What is stored

Extends `audit_logs` (JSONB, append-only). Today it records `proposal_created`, `approved`, `rejected`,
`auto_applied`, `auto_apply_failed`, `pr_opened`, `pr_failed`. Missing for learning: the verify result
(needs step 3 of the plan, W6) and a final outcome. Proposed record per incident, as audit rows or one
`incident_outcome` row:

| Field | Source |
|:--|:--|
| detected reason, workload kind, namespace | detector |
| remediator id and version, plan (change set, redacted) | decide |
| path (auto / approved / manual) and time of each stage | act |
| verify result: healthy, still failing, reverted; time to healthy | verify (new) |
| human action: approve, reject, edit; reason code | Slack |
| explanation text id (not the text) | explain |

Privacy: stored after the redaction module (W11), so env values, tokens and log content are masked or
omitted; keep identifiers (namespace, workload, reason) but not raw logs. User identity is the Slack id
already in `actor`. Retention is a setting; a deletion path by incident id is needed before any
retrieval store exists.

### 7.3 Feedback capture in Slack

- Approve / Reject already exist (`slack_webhook.py`). Add a required **reason code** on Reject (wrong
  fix, not an incident, too risky, already fixed) as a Slack select or modal; free text is optional
  and redacted.
- A "was this fix right?" pair of buttons on the follow-up explanation (auto-applied and approved
  paths). Thumbs on the model's *explanation* are stored separately from feedback on the *fix*.
- Feedback is advisory data. It never edits a runbook and never changes policy by itself.

### 7.4 Is a runbook getting better? Metrics

Per remediator version, per failure type: **fix rate** (verified healthy / attempts), **revert rate**
(verify failed and reverted), **reject rate** (human rejected or edited), **manual rate** (no
automatic plan), **MTTR** (detect to verified healthy), plus count of repeat incidents on the same
workload inside a window. A runbook change is judged by these on the same failure type before and
after, with a minimum sample size (not defined here; to be chosen once real volume is known). Metrics
are SQL over the outcome records; no new service. Exporting them to Prometheus is optional and
deferred.

### 7.5 Promotion path (the only way behaviour changes)

1. Report lists recurring `manual` cases, high revert or reject rates, slow MTTR.
2. A human picks one and writes or tweaks a remediator.
3. The PR must include a regression test and a **golden case** (recorded redacted cluster state to
   expected plan) in the offline eval suite; the PR template asks for the before metrics.
4. Review, merge, release. Auto-approve vs approval-required policy is unchanged by promotion.

An optional assist: a model may draft the runbook PR from the report. A human still reviews it and
the tests gate it.

### 7.6 Retrieval of past incidents

Optional, later (stage 4): pgvector over *resolved, redacted* incident summaries to enrich the
explanation and Slack answers ("similar incident last week was fixed by raising memory"). Retrieval
never selects or parameterises an action, and retrieved text is treated as untrusted prompt input.

### 7.7 Fine-tuning or model training: probably not worth it

- The fix path is code, so a tuned model cannot improve it.
- What a tuned model would affect is wording of explanations, a low-value target versus the cost of
  curating data, redaction guarantees for training data, hosting, and re-tuning on every model change.
- Volume is likely too small; failure modes repeat and are better captured as code and tests.
- Revisit only if the chat path shows a measurable routing or answer-quality gap in the eval suite
  that prompts and retrieval cannot close. Not verified; judgement based on the architecture.

### 7.8 Where it sits in the staging plan

- Outcome and verify records, reason codes: **stage 1/2** (they depend on verify and redaction).
- Metrics queries and the promotion-PR template: **stage 2**, plain SQL and docs.
- pgvector retrieval: **stage 4**, as already planned.
- Everything else (dashboards, model drafting of runbooks, fine-tuning): **stage 5**, on its own decision.

### 7.9 Relation to the v1 target

Section 6 adopts the lean v1 diagram, which already contains this loop (feedback and 10-minute health
check, resolution traces, verified runbooks, graduation PR). Section 7 is the detailed version, and
where they differ the constraints in 6.2 win.

## 8. v2: future architecture (long-term, not current scope)

The owner kept the diagram below as the long-term (v2) target; v1 is section 6. It is a direction, not a
commitment: nothing in it is scheduled except where section 8.2 says so.

![HavCon v2 future architecture](v2-future-architecture.png)

**The incident path stays deterministic.** Detect, decide, act and verify are code (option B). The
command-center agent, the LLM router and the domain agents serve Slack questions, reports and
evidence gathering; they are never a hop on the incident path and never decide permissions.

### 8.1 Deferred (in the diagram, not planned)

| Item | Status |
|:--|:--|
| Redis (state cache, shared agent state) | Deferred. Postgres covers state until measured otherwise |
| API gateway (Envoy / Kong) | Deferred. Slack HMAC verification is the only ingress today |
| Keycloak / full IdP | Deferred. Slack ids mapped to roles first; Dex/OIDC only when a web UI exists |
| OPA | Deferred. Role checks as plain code first |
| Cloud agent (multi-cloud, Terraform) and multi-cloud provisioning | Deferred. No code today |
| Observability agent (Prometheus, Loki, Tempo) | Deferred until a real read-only backend is wired |
| Web portal | Deferred. Slack only |
| Separate MCP server per domain | Deferred. Only per external system, when it earns its deployment |

### 8.2 Staging plan

1. **Act-first path and honest docs.** Option B, plus the docs corrections (W10).
2. **Redaction and RBAC.** Redaction module (W11), Slack-id-to-role config, deterministic authz at
   approval and tool boundaries, namespace scoping (W4).
3. **Command center with DevOps and FinOps domains.** Chat and reports only; domain interface as in
   option E; local/third-party routing by role and data class.
4. **pgvector runbook and past-incident retrieval**, once there is a corpus.
5. **The rest**, each item only on its own decision: section 8.1 items, in the owner's order.

Evaluation suites arrive with each stage, not at the end. Learning from feedback (section 7) is
staged inside this plan. v1 (section 6) is stages 1 to 3 of it.

### 8.3 Named tools are unverified candidates

The diagram names Presidio, LiteLLM, Langfuse, Promptfoo and ParadeDB (`pg_search`). None has been
checked against primary documentation for licence, maintenance, fit or Kubernetes deployment, and none
is a dependency. Each must be evaluated before adoption; in-repo options exist for some (the existing
provider profiles for model routing, pytest for evals, pgvector for retrieval). A CNCF submission
should prefer fewer, well-understood dependencies.
