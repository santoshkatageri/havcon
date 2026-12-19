---
name: 11-self-heal-pr
description: Use after incident triage to deliver a guarded GitOps/code remediation PR through Stages 1-5 without mutating production directly.
---

# Stage 6: Operate — Guarded Self-Heal PR

Remediate incidents through version-controlled PRs that pass the same Stages 1–5 as feature work.

## Rules
- **No Direct Prod Mutation:** Never run mutating `kubectl`, `docker compose`, SSH, or SQL against production; express fixes as commits in a registered worktree (`fix/heal-<incident-id>`).
- **Same Gates:** Claim the slice (`/05`), build (`/06`), prove (`/07`), pass RTIE (`/08`), then ship (`/09`).
- **Blast Radius & Rollback:** Every PR states incident ID, affected workloads, policy compliance (resource limits, protected namespaces), and the exact revert command.
- **Approval Gate:** When `HAVCON_PROD=1`, or the fix touches schemas or secrets, require explicit human approval via Slack or GitHub review before merge.
