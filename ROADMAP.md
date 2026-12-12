# Havcon — Development Targets (Incident Command roadmap)

This file turns the AI incident-management charter into **development targets** for Havcon:
what each capability must do, where the code stands today, and the milestone and tests that prove
it is done. Milestones `M1`–`M6` are the shipped MVP (see `MVP_STATUS.md`). New work starts at `M7`.

The operational policy these targets implement lives in the GitOps repo:
`ship-boring-ops/runbooks/havcon-ai-incident-governance-rollout.md`.

## Ground rules that apply to every target

- **Human authority is final.** The AI proposes, orchestrates and documents. Anything that changes
  runtime behaviour in `staging` or `prod` needs an explicit human approval recorded in `audit_logs`.
- **Production changes go through GitOps PRs and a human approval** (`HAVCON_PROD=1`). In non-production, auto-approve
  mode patches the Deployment directly (or commits to the GitOps repo for Argo CD apps), verifies it and reverts it if
  the workload does not become healthy; that needs a namespaced `patch` Role (see `docs/self-heal.md`). The shipped
  cluster role is read-only.
- **No secrets in git.** Every credential arrives through the `havcon-secrets` Secret or env vars.
- **One environment at a time.** A target is proven in `dev` before it is enabled in `staging`, and
  in `staging` before `prod`. `prod-dr` never receives automated remediation.
- **Offline-first stays true.** Every new capability ships with a simulated provider so `pytest`
  and `python -m src.demo` keep running with no cluster and no credentials.

## Capability map

| # | Capability | Today | Target milestone |
|--:|:--|:--|:--|
| 1 | AI-driven incident command and orchestration | CrashLoop detection + one Slack proposal per incident | M7, M8 |
| 2 | Automated workflow governance (tasks, SLA/OLA, escalation) | Approval queue only (pgmq) | M9 |
| 3 | Intelligent documentation and knowledge management | Append-only `audit_logs`; `incident_memory` schema-only | M10 |
| 4 | 24/7 human-in-the-loop oversight | Signed Slack approve/reject, idempotent, PR-only | M11 |
| 5 | AI development liaison | Not present | M12 |
| 6 | Transformation to zero-touch coordination | Manual bridges and ticket updates | M8–M10 (outcome) |
| 7 | Performance engineering of the playbook | Not present | M12, M13 |

---

## 1. AI-driven incident command and orchestration

**Goal:** the AI owns the incident lifecycle end to end — detect, classify, open a bridge, notify the
right people, and keep coordinating cross-functional responders until closure.

**Today (verified in code):**
- `src/workflows/watcher.py` detects crash-looping pods by polling (`--once` under a CronJob). Dedupe
  state is kept in the store (Postgres in-cluster), so the cooldown survives between runs.
- `src/incident.py` plans one remediation per incident, applies it under the approval policy, verifies it and
  records the outcome; `src/workflows/crash_triage.py` builds the Slack blocks.
- There is no incident object, no severity, no bridge, no responder routing.

**Targets:**

| ID | Target | Acceptance test |
|:--|:--|:--|
| IC-1 | First-class `Incident` model: id, env, service, severity, state, commander, timestamps | Unit test creates, transitions and persists an incident in Postgres and in memory |
| IC-2 | Severity classifier (`SEV-1`…`SEV-4`) from impact + blast radius, with reasons | Golden tests: fixture signals map to the expected severity and reason text |
| IC-3 | Lifecycle state machine: `detected → triaging → mitigating → monitoring → resolved → pir` | Illegal transitions raise; every transition writes an audit row |
| IC-4 | Automated bridge creation for `SEV-1`/`SEV-2` (dedicated Slack channel or thread) with summary, hypothesis, impacted services, next update time | Simulated Slack provider records channel creation and the opening post |
| IC-5 | Participant notification from an on-call/ownership map (platform, app, data, network, security) | Given an ownership map fixture, the right responders are invited per service |
| IC-6 | Persistent dedupe + continuous watch mode (Kubernetes watch stream) | Two watcher processes for the same incident yield exactly one incident |

**Milestones:** `M7` = IC-1, IC-2, IC-3, IC-6. `M8` = IC-4, IC-5.

## 2. Automated workflow governance

**Goal:** the AI assigns incident tasks, posts status updates on a cadence, and escalates on
real-time SLA/OLA risk — without anyone chasing it manually.

**Today:** approvals flow through the pgmq queue `remediation_approvals`. No task model, timers,
SLA tracking or escalation exist.

**Targets:**

| ID | Target | Acceptance test |
|:--|:--|:--|
| WG-1 | Task model with owner, due time, dependencies and state `new → in_progress → blocked → done` | Unit tests for assignment, blocking and completion |
| WG-2 | Rule-based task assignment from the ownership map, overridable by the commander | Override is honoured and audited |
| WG-3 | Status-update cadence by severity: SEV-1 10 min, SEV-2 15 min, SEV-3 30 min | Time-injected test (fake clock) asserts updates fire on schedule |
| WG-4 | SLA/OLA policy file per service and environment (YAML in the GitOps repo, not in code) | Policy loader validates schema; bad policy fails closed |
| WG-5 | Escalation triggers: SEV-1 unresolved 15 min, SEV-2 30 min, SLA breach risk > 80%, two failed remediations → lock auto-actions | Fake-clock tests cover every trigger and the lock |
| WG-6 | Escalation cannot be muted for SEV-1/SEV-2 | Test asserts a mute request is rejected and audited |

**Milestone:** `M9`.

## 3. Intelligent documentation and knowledge management

**Goal:** every incident produces a live timeline, an executive summary and a draft Post-Incident
Review built from raw diagnostic data, and past incidents inform new ones.

**Today:** `audit_logs` is append-only JSONB with actor and action. `incident_memory` (pgvector) is
created by the schema but nothing reads or writes it. The supervisor already drafts an executive
Slack report for the digest flow.

**Targets:**

| ID | Target | Acceptance test |
|:--|:--|:--|
| DK-1 | Real-time incident timeline rendered from `audit_logs` (Markdown + Slack thread) | Snapshot test of a rendered timeline for a fixture incident |
| DK-2 | Executive summary draft: impact, duration, customer effect, mitigation, next steps | Required sections present; numbers trace to audit/provider data, never invented |
| DK-3 | PIR draft: root-cause hypothesis with evidence, contributing factors, what worked/failed, actions with owner and due date | Template conformance test; every claim cites a timeline entry or diagnostic |
| DK-4 | PIR published as a PR (Markdown) to a docs location, linked to incident id and remediation PRs | Mocked GitHub provider receives the PR with correct links |
| DK-5 | Vector memory: write resolved incidents to `incident_memory`; retrieve similar past incidents during triage | Integration test against live pgvector returns the seeded similar incident |
| DK-6 | Replace fixed `estimated_monthly_savings = 138.70` with a value derived from the cost provider | Test asserts savings change when provider costs change |

**Milestone:** `M10`.

## 4. 24/7 human-in-the-loop oversight

**Goal:** humans can review, approve, intervene, override and escalate at any point, and every
intervention is attributable.

**Today (verified in code):** Slack HMAC verification with a 300 s replay window, fail-closed when the
signing secret is empty, duplicate-click and replay protection, read-only RBAC, PR-only changes.
**Gap:** any Slack user who can click the button can approve — there is no approver allow-list.

**Targets:**

| ID | Target | Acceptance test |
|:--|:--|:--|
| HL-1 | Approver authorization per environment (allow-list / Slack user group); `prod` needs an incident-commander role | Unauthorized approve is rejected and audited |
| HL-2 | Pause / resume automation per incident and per environment | While paused, no proposals or escalations are emitted |
| HL-3 | Override AI severity and AI plan, with a mandatory reason code | Override without reason is rejected; with reason it is audited with operator id |
| HL-4 | Manual force-escalation to extra responders | Escalation event recorded and responders notified |
| HL-5 | Environment policy matrix: auto-apply allowed only in `dev` for low-risk changes; `staging`/`prod` always require approval | Table-driven test over env × risk level |
| HL-6 | Two-person rule for `prod` high-risk changes | Second distinct approver required before PR is opened |

**Milestone:** `M11`.

## 5. AI development liaison

**Goal:** a structured loop between Operations and AI development so diagnostic tools and models are
improved where they cost MTTR.

**Targets:**

| ID | Target | Acceptance test |
|:--|:--|:--|
| AL-1 | After every SEV-1/SEV-2, auto-open a "playbook gap" issue from the PIR: missed signal, wrong diagnosis, slow step | Mocked GitHub provider receives an issue with PIR link and labels |
| AL-2 | Label taxonomy: `policy`, `prompt`, `diagnostic-tool`, `integration`, with expected MTTR impact | Issues without a category are rejected by the generator |
| AL-3 | Evaluation harness: replay recorded incidents against the agent graph and score diagnosis accuracy | `pytest -m eval` runs offline on fixtures and outputs a score |

**Milestone:** `M12`.

## 6. Transformation to a zero-touch ecosystem

**Goal:** replace manual bridge calls and manual ticket updates with AI-driven coordination, while
keeping the human approval gates.

This is the outcome of M8–M10 rather than separate code. It is measured by:

| Manual step today | Replaced by | Target |
|:--|:--|:--|
| Someone opens a bridge and invites people | IC-4, IC-5 | 100% of SEV-1/SEV-2 bridges opened by the AI |
| Someone posts status updates | WG-3 | 0 missed update intervals |
| Someone chases owners and escalates | WG-5 | 100% of SLA-risk escalations fired by rule |
| Someone writes the timeline and PIR | DK-1–DK-4 | PIR draft ready within 1 hour of resolution |
| Someone updates the ticket | Ticketing adapter (Jira/ServiceNow) behind a provider interface | Optional, after M10 |

## 7. Performance engineering

**Goal:** the incident playbook measurably improves with every incident.

**Targets:**

| ID | Target | Acceptance test |
|:--|:--|:--|
| PE-1 | KPI computation from `audit_logs`: MTTD, MTTR (median, P90), escalation precision, AI-remediation success rate, rollback rate, PIR acceptance rate, 30-day recurrence | Unit tests over a fixture audit log produce known KPI values |
| PE-2 | Weekly KPI digest per environment, posted to Slack (extends `daily_digest.py`) | Digest rendered from simulated data |
| PE-3 | Promotion gate: block enabling a capability in the next environment if KPIs regress vs baseline | Gate returns `blocked` on a regressed fixture |
| PE-4 | Prometheus metrics endpoint for incident counts, durations and escalation counts | `/metrics` exposes the expected series |

**Milestones:** `M12` = PE-1, PE-2. `M13` = PE-3, PE-4.

---

## Milestone plan

| Milestone | Scope | Proven in |
|:--|:--|:--|
| M7 | Incident model, severity, lifecycle, persistent dedupe + watch mode | dev |
| M8 | Bridge creation and participant notification | dev |
| M9 | Tasks, status cadence, SLA/OLA policy, escalation | dev → staging |
| M10 | Timeline, executive summary, PIR draft, vector memory, real savings | dev → staging |
| M11 | Approver auth, pause/override, env policy matrix, two-person rule | dev → staging → prod |
| M12 | Liaison loop, eval harness, KPI computation + digest | staging → prod |
| M13 | KPI promotion gate, Prometheus metrics | prod |

M11 must land before any automated escalation or remediation is enabled in `prod`.

## Environment enablement gates

| Gate | dev → staging | staging → prod |
|:--|:--|:--|
| Simulations / real incidents | ≥ 5 simulated, ≥ 2 real | escalation drills 100% correct |
| Unauthorized actions | 0 | 0 |
| PIR drafts accepted without major rewrite | ≥ 80% | ≥ 80% |
| MTTR vs baseline | ≥ 15% better | no regression |
| High-risk false positives | — | none in 14 consecutive days |

## Prerequisites carried over from the MVP

These block the targets above from being proven live and stay first in the queue:

- Push the Havcon CI workflow so `ghcr.io/santoshkatageri/havcon` images exist.
- Deploy Postgres (pgvector + pgmq) and Prometheus for the dev cluster.
- Prove the live loop once in dev: real watcher run → Slack proposal → approve → real PR.
