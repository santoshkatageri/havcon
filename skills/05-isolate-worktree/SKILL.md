---
name: 05-isolate-worktree
description: Use before editing any files for a feature, bugfix, or self-heal remediation to isolate work in a dedicated Git worktree and branch from origin/main.
---

# Git Worktree Isolation

Never make edits on `main` or inside a dirty shared checkout.

## Steps
1. Fetch latest refs and check active PRs to avoid duplicate work:
   ```bash
   git fetch origin
   gh pr list --state open
   ```
2. If a worktree already exists for this exact task/slice, reuse it after rebasing on `origin/main`.
3. Otherwise create a sibling worktree:
   ```bash
   git worktree add ../wt-<task-slug> -b feat/<task-slug> origin/main
   cd ../wt-<task-slug>
   ```
4. Use `--force-with-lease` only on your own task branch.
