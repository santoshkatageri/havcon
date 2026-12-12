# Havcon — Architecture

Havcon is a human-in-the-loop DevOps + FinOps agent for Kubernetes. It watches a cluster for
crashing workloads, diagnoses them with an LLM supervisor that coordinates two specialists, prices the
impact in dollars, and asks a human in Slack to approve a GitOps pull request. Nothing is written to a
cluster: the only side effect is a pull request, and only after a person clicks Approve.

This document describes the architecture as built in this repository. Every claim below maps to a file
in `src/`, `sql/` or `manifests/`.

---

## 1. Runtime topology

Three processes, one database. They never call each other directly; they share PostgreSQL.

```
                        ┌──────────────────────────────┐
                        │  Kubernetes API (read-only)  │
                        └───────────────┬──────────────┘
                                        │ list pods / logs / events / deployments / HPAs / nodes
                                        │
   ┌────────────────────────────────────┴────────────────────────────────────┐
   │                                                                          │
   │  PROCESS 1 — Watcher            PROCESS 2 — Slack Gateway                │
   │  src/workflows/watcher.py       src/api/slack_webhook.py                 │
   │  python -m src.workflows        uvicorn ...:app --port 8000              │
   │  .watcher --once                                                         │
   │  (batch / cron)                 (long-lived HTTP service)                │
   └───────────────┬─────────────────────────┬────────────────────────────────┘
                   │                         │
                   │  enqueue proposal       │  read + archive proposal
                   │  write audit row        │  write audit row
                   ▼                         ▼
        ┌──────────────────────────────────────────────────────┐
        │  PostgreSQL 17                                       │
        │    pgmq queue  remediation_approvals                 │
        │    table       audit_logs        (append-only)       │
        │    table       incident_memory   (pgvector, unused)  │
        └──────────────────────────────────────────────────────┘
                   │
                   │  on Approve
                   ▼
        ┌──────────────────────────────┐        ┌───────────────────────────┐
        │  GitHub API (PyGithub)       │        │  Slack API (WebClient)    │
        │  branch + pull request       │        │  chat.postMessage         │
        └──────────────────────────────┘        └───────────────────────────┘
```

`src/store.py` decides at startup whether the database is real or in-memory, so the same code runs with
or without PostgreSQL.

---

## 2. Component layers

| Layer | Module | Responsibility |
|:--|:--|:--|
| Entry points | `src/workflows/watcher.py`, `src/api/slack_webhook.py`, `src/demo.py` | Trigger a scan, receive Slack callbacks, run a scripted demo |
| Orchestration | `src/workflows/crash_triage.py`, `src/workflows/daily_digest.py` | Turn a detection into a proposal, an audit row and Slack blocks |
| Agent graph | `src/agents/supervisor.py` | LangGraph state machine that routes between specialists |
| Specialists | `src/agents/devops_agent.py`, `src/agents/finops_agent.py` | ReAct agents over cluster tools and cost tools |
| Model | `src/llm.py` | `ChatOpenAI` when a key exists, deterministic offline model otherwise |
| Tool access | `src/mcp_client.py`, `src/providers/tools.py` | MCP servers first, local LangChain tools as fallback |
| Providers | `src/providers/` | `simulated` and `real` implementations of cluster and cost reads |
| Persistence | `src/store.py`, `src/db.py` | Postgres or memory backend behind one protocol |
| Side effects | `src/api/github_pr.py` | Branch, commit and pull request on approval |
| Schema | `sql/01_init_schema.sql` | Extensions, queue, audit table, vector memory |

---

## 3. The agent graph

`build_havcon_graph()` compiles a LangGraph `StateGraph` over `AgentState`
(`messages`, `thread_id`, `iterations`, `next_worker`).

```
        START
          │
          ▼
    ┌───────────┐   next_worker = devops_agent   ┌──────────────┐
    │ supervisor│───────────────────────────────▶│ devops_agent │
    │           │                                └──────┬───────┘
    │  router   │   next_worker = finops_agent          │
    │  LLM call │───────────────┐                      │
    └─────┬─────┘               ▼                      │
          │              ┌──────────────┐              │
          │              │ finops_agent │              │
          │              └──────┬───────┘              │
          │                     │                      │
          │◀────────────────────┴──────────────────────┘
          │        (both specialists return to supervisor)
          │
          │  next_worker = FINISH  or  iterations >= 4
          ▼
    ┌───────────┐
    │ synthesize│   one executive summary: root cause, $ impact, next action
    └─────┬─────┘
          ▼
         END
```

Two details matter:

- **Bounded loop.** `max_iterations=4` caps supervisor turns, so a confused router cannot spin forever.
- **Offline branch.** When the model reports `offline_mode`, the graph skips the ReAct agents and calls
  the tools directly with fixed arguments, then formats the results. That is what makes the demo and the
  test suite runnable with no API key.

The supervisor routes with structured output (`RouteDecision`), not free text, so routing is a typed
enum: `devops_agent`, `finops_agent`, `FINISH`.

---

## 4. Primary flow — crash to pull request

```
1  Watcher.scan_once()
     reads pods, collects reasons, keeps CrashLoopBackOff / OOMKilled / ImagePullBackOff
2  Watcher.filter_new_incidents()
     dedupe key = (namespace, workload, reason), suppressed for WATCHER_COOLDOWN_SECONDS (900s)
3  handle_pod_crash_event()
     graph.ainvoke(prompt)  ->  supervisor -> specialists -> synthesize
4  enqueue_remediation_proposal()
     pgmq.send('remediation_approvals', proposal)  ->  msg_id
5  log_audit_event(action_type='proposal_created')
6  build_approval_slack_blocks(msg_id)
     header + diagnosis + $/mo + [Approve & Open Git PR] [Reject]
7  POST /slack/actions   (human clicks)
     HMAC verify -> idempotency check -> read_and_archive_proposal(msg_id)
8a approve: audit 'approved' -> create_gitops_remediation_pr() -> audit 'pr_opened'
8b reject:  audit 'rejected', no PR
```

The proposal payload carries `thread_id`, `namespace`, `deployment_name`, `pod_name`, `file_path`,
`proposed_yaml_patch`, `estimated_monthly_savings` and the analysis text. The queue message id is the
join key between Slack button, queue row and audit trail.

---

## 5. Human-in-the-loop guarantees

| Concern | Mechanism | Where |
|:--|:--|:--|
| Authenticity | HMAC-SHA256 over `v0:timestamp:body`, compared with `compare_digest` | `_verify_slack_signature` |
| Replay | Requests older than 300 seconds rejected | same |
| Fail-closed | Empty signing secret is rejected unless `HAVCON_ALLOW_UNSIGNED=1` | `_should_allow_unsigned` |
| Double click | In-process `_processed_action_ids` set under a lock | `process_slack_action_payload` |
| Double spend | Queue message archived on first read, so a second read returns `None` | `read_and_archive_proposal` |
| Auditability | Every transition appends to `audit_logs` with actor and JSONB payload | `src/db.py` |
| No cluster writes | RBAC manifest grants `get`/`list`/`watch` only | `manifests/rbac-readonly.yaml` |

The two idempotency layers are deliberately redundant: the in-process set stops a fast double click,
the archive stops a replay after a restart.

---

## 6. Data model

```
audit_logs                          incident_memory
  id            uuid pk               id            uuid pk
  created_at    timestamptz           namespace     text
  thread_id     text  (indexed)       workload_name text
  actor         text                  summary       text
  action_type   text                  monthly_cost_impact numeric
  payload       jsonb                 embedding     vector(1536)
                                      created_at    timestamptz
pgmq queue: remediation_approvals
```

`audit_logs` is append-only by convention: nothing in the code updates or deletes a row.
`incident_memory` is created by the schema but no code reads or writes it yet — the vector-memory
retrieval step is not implemented.

---

## 7. Degradation matrix

Every external dependency has a fallback, which is why the suite runs with no credentials.

| Dependency | Real mode | Fallback | Trigger |
|:--|:--|:--|:--|
| LLM | provider profile (`ChatOpenAI` / `ChatAnthropic`) | deterministic offline model | `LLM_PROVIDER` empty or key missing |
| Cluster reads | `kubernetes` client | `SimulatedClusterProvider` | `HAVCON_CLUSTER=simulated` |
| Cost reads | OpenCost HTTP API | `SimulatedCostProvider` | `HAVCON_COST=simulated` |
| Tool transport | MCP over SSE | local LangChain tools | MCP server unreachable |
| Store | `PostgresStore` | `MemoryStore` | `HAVCON_STORE=memory`, or `auto` with a failed ping |
| Slack replies | `chat.postMessage` | log line only | `SLACK_BOT_TOKEN` empty |
| PR creation | PyGithub | test double injected as `pr_creator` | tests |

`HAVCON_STORE=postgres` is the strict setting: it still falls back, but logs a warning, so a
production deployment should assert on the store type rather than trust silence.

---

## 8. Deployment topology

### 8.1 What the manifests install today

```
namespace: havcon                     (same name in every environment; each is its own cluster)
  ServiceAccount  havcon-agent        <- used by both workloads
  ClusterRole     havcon-readonly     <- get/list/watch only
  ClusterRoleBinding havcon-readonly-binding
  ConfigMap       havcon-config       <- manifests/base/config.yaml
  Secret          havcon-secrets      <- manifests/base/secret.example.yaml (template, empty)
  Deployment      opencost                 <- manifests/base/opencost.yaml
  Deployment      mcp-servers              <- manifests/base/mcp-servers.yaml (k8s + opencost MCP)
  Deployment      gateway                  <- manifests/base/gateway.yaml, uvicorn on :8000
  Service         havcon-gateway      <- ClusterIP :80 -> targetPort http
  Ingress         havcon-gateway      <- /slack and /healthz over TLS
  CronJob         watcher                  <- manifests/base/watcher-cronjob.yaml, --once
```

`manifests/base/` is the single source of truth; `manifests/overlays/{prod,staging,prod-dr,
dev}/` carry only the per-environment differences: image tag, GitOps folder (`GITHUB_ENV_DIR`),
Slack channel, watcher schedule and ingress host. All environments now share one GitOps repository
(`santoshkatageri/ship-boring-ops`) and write into separate folders like `envs/prod` and
`envs/prod-dr`. `kubectl apply -k manifests/overlays/<env>` renders and applies one environment.
Nothing is copied between environments, so a fix in base reaches all four.

The gateway needs a public HTTPS ingress because Slack posts to `/slack/events` and `/slack/actions`.
The watcher is a batch process, so a CronJob fits better than a long-lived loop; the CLI implements
`--once` only and exits with an error in continuous mode.

Both workloads read non-secret settings from `havcon-config` and credentials from
`havcon-secrets`; no manifest carries a literal credential. The gateway runs a single replica on
purpose, because its double-click guard is an in-process set. Both run as UID 10001 with a read-only
root filesystem, all capabilities dropped and `RuntimeDefault` seccomp.

The image is built from `Dockerfile`. It installs dependencies from `pyproject.toml` and copies the
source with `PYTHONPATH=/app` instead of installing a wheel, because the wheel flattens the modules to
top level and would break every `from src...` import.

### 8.2 Physical zones

The logical planes in section 2 do not map one-to-one onto clusters. Physically there are three
zones, and only two of them are deployed.

| Zone | Deployed? | Contents |
|:--|:--|:--|
| Client | No | Slack (hosted service) and the humans using it. The only artefact is the Slack app registration, whose request URL points at the hub |
| Control hub | Yes, once | Approval gateway, supervisor and specialist agents, incident orchestrator, document generator, scheduled jobs, policy loader, and the Postgres data store |
| Spoke | Yes, once per target cluster | Watcher, Kubernetes MCP server, OpenCost, read-only service account, and the GitOps controller |

`prod-dr` is a spoke like any other, but it never receives automated remediation.

### 8.3 Hub hosting options

Three placements were evaluated for the control hub.

| Option | Hub runs as | Assessment |
|:--|:--|:--|
| A. Namespace in every target cluster | Full stack in each of dev, staging, prod, prod-dr | Rejected. Four upgrade points, four data stores, and no global incident view |
| B. Dedicated hub cluster | One Kubernetes cluster with Postgres | Accepted baseline. Keeps one control plane for all spokes and uses the same operational toolchain |
| C. Serverless hub | API Gateway + Lambda + Step Functions + SQS + Fargate + Aurora | Deferred. Operationally viable but adds a second toolchain and migration complexity before MVP |

**Decision for MVP:** containerized control hub on Kubernetes (option B), with spoke clusters dialing
out to that hub. This keeps architecture and operations uniform while preserving a direct path to T2.

The hub is deployed as three runtime deployments:

| Deployment | Responsibilities |
|:--|:--|
| `gateway` | Slack ingress (`/slack/events`, `/slack/actions`), approval intake, PR trigger |
| `control-worker` | Incident lifecycle orchestration, task/escalation scheduling, governance steps |
| `agent-runtime` | LangGraph supervisor + DevOps/FinOps specialists, MCP client calls, report generation |

All control-plane state stays in Postgres (`pgvector` + `pgmq`).

Runtime tiers:

| Tier | Purpose | Shape |
|:--|:--|:--|
| T0 | local development | Docker Compose on a VM |
| T1 | single-node cluster | k3s (`kn-dev`) with in-cluster ingress |
| T2 | managed HA | managed Kubernetes + managed Postgres |

Serverless hub remains a future option after MVP hardening, not the active recommendation.

### 8.4 Spoke contents

Each target cluster runs the same small set, installed from a `spoke` overlay rather than the current
all-in-one base:

```
namespace: havcon
  ServiceAccount  havcon-agent        <- get/list/watch only
  ClusterRole     havcon-readonly
  Deployment      mcp-servers              <- Kubernetes MCP, read-only
  Deployment      opencost                 <- cost model, reads Prometheus
  CronJob         watcher                  <- --once, posts incidents outbound to the hub
  GitOps controller                        <- Argo CD, syncs envs/<env> from ship-boring-ops
```

Spokes call out to the hub; the hub does not call in. That keeps every cluster's API server closed to
the internet, which matters for kn-dev, where only 80 and 443 are reachable.

### 8.5 Execution plane

The execution plane is the path an approved change takes to a cluster. Havcon never writes to a
cluster API:

1. The gateway records the human approval in `audit_logs`.
2. The bot opens a pull request against `ship-boring-ops`.
3. A human merges it.
4. The GitOps controller in the target cluster pulls the change and applies it.

Nothing deploys this plane today: changes are applied by hand with `kubectl apply -k`. Adding a
controller per cluster is what turns the plane into an actual mechanism rather than a convention.

### 8.6 Consequences for the code

- `manifests/base` splits into a `hub` part (gateway, agents, data) and a `spoke` part (watcher, MCP,
  OpenCost, read-only RBAC, GitOps controller).
- Every incident, audit row and pull request carries the cluster and environment it came from, so one
  hub can serve several clusters.
- `ship-boring-ops` gains a GitOps controller per environment.

---

## 9. Known gaps

These are real and unproven, not oversights in the description:

- `incident_memory` and pgvector retrieval are schema-only.
- The watcher has no continuous mode; it runs only as `--once` under the CronJob, and its dedupe state
  is in-process, so `WATCHER_COOLDOWN_SECONDS` does not carry across runs.
- `estimated_monthly_savings` in the watcher path is a fixed `138.70`, not derived from the cost provider.
- No real `kind` cluster run, no real Slack app, no real GitHub PR has been exercised end to end.
- Defaults were sanitized to placeholders; production values must come from Secrets/env at deploy time.
- Runtime image/version promotion is still manual; CI image build and promotion gates are pending.
