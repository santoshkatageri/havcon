---
name: 14-rl-feedback-loop
description: Use after a PR merges, an incident closes, or a FinOps change is verified, to score the run with a verifiable reward and update Reflexion guardrails and harness routing.
---

# Stage 7: Learn & Evolve — Verifiable RL Feedback Loop

Rewards come only from verifiable signals (CI, registry, metrics), never from agent self-assessment.

## Reward (`-1.0` to `+1.0`)
Each signal scores in `[-1, +1]`; reward is the weighted mean, clipped.

| Track | Signal | +1 | -1 |
|---|---|---|---|
| SDLC | First-pass CI | green on first push | red after 2+ pushes |
| SDLC | RTIE round | PASS in round 1 | BLOCKER after round 2 |
| SDLC | LoC adherence | ≤400 changed LoC | >2× cap |
| SDLC | Token efficiency | below slice-type median | >2× median |
| DevOps | MTTR | below service SLO | exceeds SLO 2× |
| DevOps | Recurrence | none within 14 days | same root cause recurs |
| Platform | USD saved | verified by OpenCost after 7 days | cost rose |

## Updates
1. **Reflexion Guardrails:** For reward < 0, write a one-line lesson (trigger → rule) with embedding into the `pgvector` guardrails table; retrieve top-k by similarity at Stage 0 and Stage 2 of later runs.
2. **Harness Routing:** Update a contextual bandit (context: slice type, language, size; arm: harness+model) with the reward. Routing changes land as a PR to `ecosystem/gateway/headroom.yaml`, not live config.
3. **Audit:** Store reward, signals, and `verified_head_sha` with the registry entry.
