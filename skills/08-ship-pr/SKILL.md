---
name: 08-ship-pr
description: Use when code and evidence are ready to clean AI prose tells, open a focused Pull Request, and iterate on automated review findings until clean.
---

# Ship & Review Loop

## Steps
1. **Unslop:** Remove buzzwords, filler phrasing, and redundant narration from commit messages, PR title/body, comments, and docs.
2. **Open PR:** Push branch and open a single-slice PR with `## Summary`, `## Slice / Issue`, and `## Evidence`.
3. **Review Loop:** Address every valid CI failure and automated code review finding, re-run verification checks, and push updates until 0 unresolved actionable findings remain.
4. **Human Gate:** Output the PR URL and test status. Never merge unless explicitly instructed.
