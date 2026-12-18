---
name: 11-finops-rightsize
description: Use when analyzing Kubernetes cluster spend, VM utilization, or LLM gateway token usage to propose safe right-sizing and model-routing optimizations via PR.
---

# Closed-Loop FinOps Right-Sizing

Eliminate compute and LLM token waste without compromising reliability SLOs.

## Steps
1. **Collect Utilization & Spend:** Query OpenCost (CPU/memory requests vs. p95 usage) and AI Gateway token/cost logs per task/model.
2. **Identify Waste:** Flag over-provisioned workloads (>50% idle headroom over 7 days), orphaned sandboxes, or simple tasks routed to expensive frontier models.
3. **Open Optimization PR:** Create a PR updating resource requests/limits or `config/llm-providers.yaml` routing rules with projected monthly savings and p95 headroom proof.
