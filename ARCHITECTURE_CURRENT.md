# Havcon — Current Architecture and Tech Stack

Status as of 2026-12-10, repository `santoshkatageri/havcon` at `b0bdd82`, branch `main`.
This document records the target architecture agreed across the design discussion, and separates it
from what is actually implemented today. Where the two differ, section 11 says so explicitly.

---

## 1. What the product is

A human-in-the-loop DevOps and FinOps agent. It watches Kubernetes environments, reasons about
incidents and cost, and decides a fix with deterministic code. In production (`HAVCON_PROD=1`) it waits for a
human to approve; approved changes travel as pull requests through a GitOps repository and are reconciled by a
controller inside the target cluster. In non-production (the default when the flag is unset) it applies the fix
itself, either by patching the Deployment or by committing to the GitOps repo for Argo CD apps, then verifies it
and reverts a direct patch that does not heal the workload. See `docs/self-heal.md`.

The commercial shape is open core: a self-hostable control plane, with a hosted multi-tenant edition
and enterprise governance add-ons on top.

---

## 2. Runtime architecture — eleven logical services, three deployments

The service boundaries are logical. On day one they ship as three deployments, and split only when
scaling or release cadence actually diverges. One repository, one image, several entrypoints.

| Deployment | Logical services inside it | Why grouped |
|:--|:--|:--|
| `gateway` | Slack ingress, HMAC verification, API facade, 3-second ack | Public attack surface; must answer Slack even when the rest is degraded |
| `control-worker` | Orchestrator, scheduler, policy, GitOps, evidence, notifications | All short, database-bound work with the same scaling profile |
| `agent-runtime` | LangGraph supervisor, DevOps and FinOps specialists, MCP clients | Long-running and memory-hungry; scales on a different axis |

The full boundary list, for when they split:

| Service | Owns |
|:--|:--|
| `gateway` | Slack ingress, HMAC, ack, API facade |
| `identity` | OIDC, enrollment tokens, certificate issuance and rotation, RBAC |
| `registry` | Orgs, projects, workspaces, environments, cluster identity |
| `orchestrator` | Incident lifecycle state machine, durable waits, approvals |
| `scheduler` | Timers, escalation, digests, SLA and OLA clocks |
| `agent-runtime` | Supervisor, specialists, MCP tool calls |
| `policy` | Policy packs, evaluation, simulation |
| `gitops` | PR creation, promotion, merge tracking |
| `evidence` | Audit log, timeline, PIR, immutable records |
| `reporting` | Snapshots, current state, KPI rollups, estate view |
| `spoke` | Watcher, Kubernetes MCP, OpenCost, read-only RBAC — runs in the customer cluster |

Four splits are explicitly forbidden because they break correctness rather than just adding latency:
the supervisor from its specialists (shared graph state), the audit write from the action it records
(must commit together), policy from the decision point (approving against stale policy), and the
registry from identity (both validate the hottest path).

---

## 3. Tech stack

| Layer | Choice | Note |
|:--|:--|:--|
| Language | Python 3.11 | Debian 12 base image |
| Agent framework | LangGraph | Supervisor plus DevOps and FinOps ReAct specialists |
| Tool protocol | MCP | Kubernetes and OpenCost servers, `stdio` today |
| HTTP API | FastAPI on uvicorn | Port 8000, single replica today because the double-click guard is in-process |
| Control database | PostgreSQL with `pgvector` | Audit, incident state, workflow rows, vector memory |
| Queue | `pgmq` | SQL-only install on RDS, or a `SKIP LOCKED` table with a reaper as fallback |
| Estate view store | Document NoSQL | Read-only projection; never a system of record |
| GitOps | Argo CD, pull-based | One controller per target cluster, syncing its own `envs/<env>` folder |
| PR automation | PyGithub | The only component holding a Git credential |
| Chat | Slack Events and Interactivity | HMAC-verified, public HTTPS ingress required |
| Packaging | Container image | kustomize today, Helm chart planned for self-host |
| Orchestration | Kubernetes | k3s for dev, managed multi-AZ for production |
| Human auth | OIDC / SSO | Group-to-role mapping, MFA at the IdP |
| Machine auth | mTLS with short-lived JWT sessions | Per-environment identity, cloud-agnostic |
| Telemetry inputs | Prometheus, OpenCost | Read-only |
| Tests | pytest | `.venv/bin/pytest -q` — 49 passed, 5 deselected |

No managed queue, scheduler or function service is used. That is deliberate: it keeps the product
portable across AWS, GCP, Azure, on-premises and air-gapped installs, and it means one upgrade path
instead of one per cloud.

---

## 4. Data architecture

Two stores with different jobs, and the boundary between them is a rule rather than a preference.

| Store | Holds | Written by | Read by |
|:--|:--|:--|:--|
| PostgreSQL | `environment_registry`, `snapshot`, `event`, `audit_logs`, `pgmq` queues, `incident_memory` | Control plane services | Control plane services |
| Document NoSQL | `current_state`, `kpi_rollup`, trend documents | Projection worker only | Estate view and reporting only |

The projection worker reads committed Postgres records and upserts denormalized documents. Nothing
writes to the estate store except that worker, and nothing in the estate store can trigger a control
action. This is what lets the estate view be handed to product owners and management without also
handing them a path into control data.

Snapshots are immutable and hashed, so a report produced from them can be reproduced later and shown
to have come from a specific state. That is the difference between a dashboard and evidence.

---

## 5. Deployment topology

Three physical zones. Only two are deployed.

| Zone | Deployed | Contents |
|:--|:--|:--|
| Client | No | Slack as a hosted service, plus the humans using it. The only artefact is the Slack app registration |
| Control hub | Once | Gateway, worker, agent runtime, Postgres, policy, evidence, reporting |
| Spoke | Once per target cluster | Watcher, Kubernetes MCP, OpenCost, read-only service account, GitOps controller |

Three runtime tiers, one artefact set:

| Tier | Runtime | Database | Fits |
|:--|:--|:--|:--|
| T0 | Single VM, docker compose | Postgres container | Evaluation, demo, laptop |
| T1 | Single-node Kubernetes | Postgres container or small RDS | kn-dev today, small customers |
| T2 | Managed multi-AZ cluster, two or more replicas | RDS Multi-AZ | Enterprise control plane |

The estate view is a separate read-only service in every tier. It holds no credentials to any cluster
and cannot approve anything.

---

## 6. Environment connection and authentication

Two separate auth systems, never one token model for both.

Human authentication is OIDC against the customer's IdP, with separate clients and audiences for the
UI, the API and the estate view. In dual-plane mode the non-prod and prod planes use separate
audiences, so a non-prod token cannot call a prod control endpoint.

Machine authentication is per-environment. Enrollment works like this:

| Step | What happens |
|:--|:--|
| Register | An environment record is created with `org`, `project`, `environment`, `cluster_id`, `risk_tier`, `owner_team`, `status` |
| Enroll | The operator receives a one-time token valid for 10 to 30 minutes |
| Exchange | The spoke swaps the token for a long-lived identity: an mTLS client certificate whose CN and SAN carry the scope |
| Steady state | Heartbeat plus events, signed, with a short-lived session token derived from the certificate |
| Revoke | Disabling the environment record denies the next call; the certificate is distrusted and the cluster is quarantined |

**The spoke contract is outbound-only.** A spoke dials the hub; the hub never dials in. That keeps
every cluster's API server closed to the internet, which is what makes kn-dev work with only 80 and
443 reachable, and it means onboarding needs no firewall change on the customer side.

---

## 7. Execution plane

The execution plane is the path an approved change takes to a cluster. It is pull-based GitOps, and
the AI has no write path to any cluster.

1. The gateway records the human approval in `audit_logs`, in the same transaction as the state change.
2. The GitOps service opens a pull request against `ship-boring-ops`.
3. A human merges it.
4. The Argo CD instance inside the target cluster pulls the change and reconciles.

Promotion is explicit and one environment at a time: dev, then staging, then prod, then prod-dr. Each
stage emits a signed attestation recording pass, block or waiver, with the approver identity.

---

## 8. Operating modes

| Mode | Control authority | Estate view | Fits |
|:--|:--|:--|:--|
| Single plane | One hub manages QA, preprod, prod and DR | Read-only, inside the same deployment | Startups and small teams |
| Dual plane | Non-prod plane for QA and preprod; prod plane for prod and prod-dr | Read-only federation across both | Large teams and enterprises |

Transition triggers from single to dual plane, any one of which is sufficient: a compliance or audit
requirement that prod control must sit in a separate trust boundary; more than one product team
sharing the hub; a prod incident where non-prod noise delayed response; a requirement for separate
prod credentials or a separate prod database; or growth past roughly ten environments. The spoke
contract and the report schemas do not change, so the migration is a deployment change rather than a
re-platform.

---

## 9. Engineering method

Spec-based development is primary, with TDD inside the risk-critical logic.

| Level | Artefact | Gate |
|:--|:--|:--|
| Domain | Incident state machine, severity, SLA and OLA, approval rules, promotion rules | Reviewed before implementation |
| API | OpenAPI per service boundary, error model, idempotency | Contract tests |
| Event | Versioned payloads with `org`, `project`, `environment`, `cluster_id`, `trace_id`, `occurred_at` | Schema compatibility check |
| Data | Postgres schema contracts, estate document schema, migration and rollback rules | Migration test |

TDD applies to policy evaluation, approval gates, promotion rules, lifecycle transitions and
authorization decisions. Scenario tests cover the paths that cross services: incident to merged PR,
failed rollout to rollback, and stale spoke to estate freshness behaviour.

---

## 10. Packaging and editions

| Edition | Control plane | Estate view | Monetized extras |
|:--|:--|:--|:--|
| Community | Self-hosted, single plane | Included | None |
| Enterprise self-hosted | Self-hosted, dual plane | Included | SSO and SCIM, advanced policy packs, compliance exports, licence key |
| Hosted enterprise | Vendor-run, per-tenant | Included | Managed upgrades, SLA, single-tenant option, bring-your-own-database |

The self-host bundle is one Helm chart with minimal and HA values files, a bootstrap script that
generates secrets into a gitignored file and never overwrites an existing one, and day-2
documentation for upgrade, backup, rotation and uninstall.

**No secret is ever committed.** Every credential is an `existingSecret` reference or an environment
variable, generated at install time or supplied by the operator.

---

## 11. What is built today versus planned

| Area | State |
|:--|:--|
| Gateway, agents, MCP clients, store, watcher CLI | Implemented in `src/`, tests passing |
| kustomize base and four overlays | Implemented in `manifests/` |
| Incident model, severity, lifecycle, dedupe | Planned, milestone M7 |
| Bridge creation and notification | Planned, M8 |
| Tasks, SLA and OLA, escalation | Planned, M9 |
| Timeline, executive summary, PIR, vector memory | Planned, M10 — `incident_memory` is schema-only |
| Approver authorization, pause, override, two-person rule | Planned, M11 |
| Liaison loop, eval harness, KPIs | Planned, M12 |
| Promotion gate and Prometheus metrics | Planned, M13 |
| Three-deployment split | Planned |
| Estate view and NoSQL projection | Planned |
| Helm self-host bundle | Planned |
| Argo CD in each target cluster | Planned — changes are applied by hand with `kubectl apply -k` today |

---

## 12. Open items

- Any Slack user can currently approve; there is no allow-list until M11 lands.
