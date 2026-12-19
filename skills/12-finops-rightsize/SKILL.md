---
name: 12-finops-rightsize
description: Use when analyzing Kubernetes cluster spend, VM utilization, or multi-model LLM token spend to propose safe right-sizing and model-routing changes via PR.
---

# Stage 6: Operate — Closed-Loop FinOps Right-Sizing

Cut compute and token waste without breaking reliability SLOs. Output is always a PR, never a live change.

## Steps
1. **Collect Utilization & Spend:** OpenCost MCP (CPU/memory requests vs. p95 usage, 7-day window) and gateway token/cost logs per task, model, and harness.
2. **Identify Waste:** Workloads with >50% idle headroom, orphaned sandboxes or worktrees, and routine tasks routed to frontier models when a cheaper model passes the same Stage 3/4 gates.
3. **Open Optimization PR:** Update resource requests/limits or routing rules (`config/llm-providers.yaml`, `ecosystem/gateway/headroom.yaml`) through Stages 1–5, with projected monthly USD savings and p95 headroom proof.
4. **Verify:** After merge, record realized savings for `/14-rl-feedback-loop`.
