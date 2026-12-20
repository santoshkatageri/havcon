# 02 · Portable architecture and decisions

## System boundaries

```mermaid
flowchart TD
  U[Operator or developer] --> ID[SSO and device verification]
  ID --> H[Havcon UI and API]
  H --> L[LangGraph coordinator]
  L --> P[Policy decision and independent review]
  L <-->|Scoped context and checkpoint| DB[(PostgreSQL)]
  L <-->|Leased job and result| R[Local or managed AI runner]
  P -->|Approved contract and immutable revision| CI[External Jenkins or GitHub Actions]
  O[ship-boring-ops or adopter equivalent] -->|Pinned automation| CI
  A[Application source and tests] --> CI
  CI -->|Terraform or selected IaC| I[Management and target infrastructure]
  CI -->|Reviewed promotion| G[Project GitOps repository]
  G --> AR[Argo CD]
  AR --> K[Target Kubernetes]
  CI -->|Cloud Run release| C[Cloud Run]
  K --> E[Evidence and user probes]
  C --> E
  CI --> E
  E --> H
  E -->|Verified outcomes| DB
  O -->|Independent bootstrap and recovery| I
  I -->|Hosts| H
```

| Owner | Authoritative assets | Explicit boundary |
|---|---|---|
| Havcon | Product UI, APIs, domain logic, decision engine, retrieval, learning, agent and execution contracts, tests | No customer configuration, infrastructure files, deployment scripts, provider-specific policy values or embedded secrets. Runtime configuration is supplied externally. |
| ship-boring-ops or substitute | Bootstrap, Terraform modules, Ansible roles, operational policy bundles, automation, CI pipelines, monitoring definitions and disaster recovery | Recover the management plane independently. Havcon can propose changes and cannot approve its own infrastructure. |
| Project and project-ops | App code and tests in one repository. Per-project environments, pinned references and overlays in the other. | Issue distinct credentials. Directory separation alone does not isolate private source. |
| Git and state backends | Git records approved desired state. Remote locked state tracks IaC ownership. Cloud APIs report observed state. | PostgreSQL records evidence and learning. It cannot overrule a stricter current policy. |

Product logic evaluates versioned policy decisions. External operations own executable policy configuration and provider-specific steps. The initial local implementation is a transition point.

## Provider and placement decisions

- Management hosting and workload target are independent selections. Support local and self-hosted first. GCP is the user's reference installation. Prove AWS as a workload target later, then qualify AWS-hosted management, Azure, private datacenter and disconnected profiles separately.
- Terraform is the default. Explicit OpenTofu and Pulumi choices require tested plan formats, provider versions and separate state migration reviews. The initial static check is incomplete. Do not count a regex match as verified provider support.
- Argo CD is the initial GitOps engine. Its host may be K3s, EKS, GKE, AKS or an existing compatible cluster. Placement may be embedded, dedicated per project by default, or centralized across approved tenants. Test compatible combinations. An embedded controller disappears with its cluster. A central controller requires independent destination permissions and documented blast radius. Flux is a later adapter.
- Use a persistent single-node K3s controller per pilot project. Protect private access, isolate Git and cluster credentials, and rehearse controller loss. Freeze promotions on stale sync. Review HA for critical environments. Platform Argo CD can be embedded in management K3s.
- Use GitHub Actions initially, Jenkins for the game pilot, and defer additional CI adapters. Kubernetes uses GitOps reconciliation. A service such as Cloud Run can use a reviewed IaC workflow directly.

## Network, identity and authority

Provide a restricted reverse proxy in front of the UI and API. Separate API, coordinator workers, scheduler, independent verification and release identities. Only an authorized worker may lease a task. Require outbound authenticated runner connectivity. Keep databases private. Workload clusters send sanitized evidence through an authenticated gateway.

Use organization OIDC with MFA, browser PKCE for CLI login, short-lived runner certificates and narrowly scoped workload federation. Keycloak and OPA are reference choices. Separate developer, reviewer, operator, approver, administrator and auditor roles. Combine role with organization, project, cloud account, environment, device trust, target, budget and approval state. Verify permissions again on dispatch and on the executor. Deny on missing evidence.

Personal CLI credentials stay in the local provider flow. Personal runners serve their authenticated owner. Shared and overnight workers use organization credentials. Use disposable sandboxes for untrusted contributions. Never accept arbitrary shell text from the control plane. Quota exhaustion queues the task or selects another approved independent reviewer. No silent fallback to a cloud model.

Use customer-selected secrets and key management, TLS, envelope encryption for sensitive artifacts with tenant-bound associated data, redaction and by-reference secrets. Rotation and device revocation stop new work and invalidate outstanding grants. Emergency access is time-limited, separately authorized and audited.

## Data and availability

PostgreSQL is the system of record for learning and execution. Support self-managed PostgreSQL first and Supabase through the same database contract after verifying extension, pooling, residency and backup compatibility. Keep pgvector optional for semantic retrieval. Use pgmq or a compatible durable queue and PostgreSQL-backed LangGraph checkpoints. Keep large sanitized evidence in protected object storage by digest. Keep identity data in a separate database and role.

An unavailable learning store must not relax policy. Use an approved deterministic fallback for non-sensitive analysis. Hold privileged operations when required authorization, audit or freshness checks cannot run. Protect budget headroom, cap task concurrency and expire leases. Keep the cleanup scheduler outside temporary clusters.
