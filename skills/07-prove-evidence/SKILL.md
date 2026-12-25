---
name: 07-prove-evidence
description: Use before Stage 4 enforcement to run deterministic repository checks and capture verifiable CLI, API, or browser evidence.
---

# Stage 3: Prove — Evidence-Driven Verification

Every slice needs objective, reproducible proof before RTIE review.

## Steps
1. **Static & Unit Checks:** Run the repo's lint, typecheck, unit and integration tests with network mocked, and `git diff --check`.
2. **Runtime Behavior:** Record failing output before the fix and passing output after (command output, JSON response, test log).
3. **UI/API Proof:** Drive the running app with Playwright MCP in headless mode; save screenshots, traces, and response bodies.
4. **Logs for Stage 4:** Write all command output to `.havcon-worktrees/<repo>/.evidence/<slice>/` (outside the worktree, never committed) so the enforcer reads logs, not claims.
5. **PR Results:** Prepare a `## Before and after results` table. Identify the baseline and candidate commits and use the same inputs and environment for both. Link artifacts and include exact verification commands in `## Evidence`.

| Improvement | Before | After | Evidence |
|---|---|---|---|
| Functional | Previous behavior or failure | Observed new behavior | Same reproduction, test, or API request on both revisions |
| UI | Baseline capture | Candidate capture | Matching state, viewport, theme, and data. Link side-by-side screenshots or include both in the row. |
| Performance | Baseline metric and units | Candidate metric and units, plus delta | Same benchmark, workload, environment, sample count and measurement method |

Use one row per improvement. For a new capability, show what the same scenario did before it existed. Label a missing baseline and explain why. Mark unmeasured outcomes explicitly. A performance improvement claim requires comparable measurements.
