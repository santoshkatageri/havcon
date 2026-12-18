---
name: 09-incident-triage
description: Use when investigating production alerts, failing pods, queue lag, or error spikes to perform read-only root cause analysis across logs, metrics, traces, and recent commits.
---

# Read-Only Incident Triage

Diagnose incidents deterministically before proposing any infrastructure or code change.

## Steps
1. **Gather Signal:** Run `python -m src.workflows.watcher --once` (or query Alertmanager/Sentry/OpenTelemetry and `pgmq` queue depth).
2. **Correlate Recent Changes:** Inspect `git log -n 10 --oneline` and recent deployments in the affected service/namespace.
3. **Check Resource & Cost Telemetry:** Query Kubernetes/container status and OpenCost metrics via MCP to distinguish OOM/throttling from application exceptions.
4. **Produce Incident Brief:** Output root cause, affected blast radius, confidence level, and whether a code fix, config/resource tweak, or commit revert is warranted.
