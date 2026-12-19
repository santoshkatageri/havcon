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
5. **Summary Block:** Prepare a `## Evidence` section with exact commands and outputs for the PR body.
