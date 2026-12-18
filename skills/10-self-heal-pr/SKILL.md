---
name: 10-self-heal-pr
description: Use after incident triage to generate a guarded GitOps/code remediation PR in an isolated worktree without mutating production directly.
---

# Guarded Self-Heal PR Remediation

Remediate incidents through version-controlled Pull Requests, respecting `HAVCON_PROD` approval rules.

## Rules
- **No Direct Prod Mutation:** Never run mutating `kubectl` or SSH commands against production; express fixes as Git commits in a sibling worktree (`fix/heal-<incident-id>`).
- **Blast Radius & Rollback:** Every remediation PR must state affected workloads, policy compliance (resource limits, protected namespaces), and the exact revert command.
- **Approval Gate:** When `HAVCON_PROD=1` (or touching database schemas/secrets), require explicit human approval via Slack or GitHub review before merge.
