---
name: 07-prove-evidence
description: Use before opening or updating a PR to run repository checks and capture verifiable before/after CLI, API, or UI evidence.
---

# Evidence-Driven Verification

Every PR must include objective proof that the change works and introduces no regressions.

## Steps
1. **Run Static & Unit Checks:** Execute the repository's lint, typecheck, test suite, and `git diff --check`.
2. **Runtime Behavior Changes:** Record failing output before the fix and passing output after the fix (command output, JSON response, or test log).
3. **UI Changes:** Capture before/after screenshots or Playwright trace output for visual inspection.
4. **Summary Block:** Prepare a concise `## Evidence` section for the PR description containing exact commands and outputs.
