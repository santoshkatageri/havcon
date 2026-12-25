---
name: 09-ship-pr
description: Use when a slice or self-heal fix has a SHA-matched RTIE PASS verdict, to clean up prose, open one focused pull request with evidence, and resolve review comments.
---

# Stage 5: Ship — Pull Request & Prose Hygiene

## 1. RTIE Gate
Refuse to open or update a PR unless the slice entry in `.havcon-worktrees/<repo>/registry.json` has `rtie_verdict.status == "PASS"` and `rtie_verdict.verified_head_sha == $(git rev-parse HEAD)`. A mismatch means new commits since review: return to Stage 4. Check with `python -m factory.cli verify-ship-gate <slice>`; it exits non-zero on a missing or stale verdict or a dirty tree.

## 2. Prose Cleanup
Before committing or opening a PR, rewrite commit messages, PR titles, PR bodies, and doc updates for a human engineer:
- Strip AI filler ("delve", "tapestry", "testament", "comprehensive", "seamlessly", "crucial", "it's important to note").
- Lead with facts: what changed, why, and the exact verification commands and results.
- Keep commit messages imperative and scoped (`feat:`, `fix:`, `docs:`, `test:`).

## 3. Open Focused PR
- Confirm `git diff --stat origin/main...HEAD` stays within one slice (~200–400 LoC excluding locks, fixtures, goldens).
- Push the branch and open the PR via GitHub MCP or `gh pr create`. Include the Stage 3 `## Before and after results` table, `## Evidence` block and RTIE verdict SHA. Verify that every functional, UI, and performance improvement has a comparison before merging.
- Resolve all CI and automated review findings. Never auto-merge `main` or `HAVCON_PROD=1` changes without explicit human approval.
