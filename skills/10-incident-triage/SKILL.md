---
name: 10-incident-triage
description: Use when investigating production alerts, failing pods or containers, queue lag, or error spikes to perform read-only root cause analysis across logs, metrics, traces, and recent commits.
---

# Stage 6: Operate — Read-Only Incident Triage

Diagnose deterministically before proposing any change. Every command in this skill is read-only.

## Steps
1. **Gather Signal:** Run `python -m src.workflows.watcher --once`, or query Alertmanager/Sentry/OpenTelemetry.
2. **Runtime Status:**
   - Kubernetes: `kubectl get|describe|logs` and events for the affected namespace (via Kubernetes MCP when configured).
   - Docker Compose VMs: `docker compose ps`, `docker compose logs --tail=200 <svc>`, and `curl -fsS <host>/healthz`.
   - Queues: `pgmq` depth and oldest-message age (`SELECT * FROM pgmq.metrics('<queue>')`).
3. **Correlate Changes:** `git log -n 10 --oneline` and recent deploys of the affected service.
4. **Resource & Cost:** Query OpenCost MCP to separate OOM/throttling from application exceptions.
5. **Incident Brief:** Root cause, blast radius, confidence, and whether a code fix, config/resource change, or revert is warranted. Hand off to `/11-self-heal-pr`.
