---
name: 05-isolate-worktree
description: Use before editing any files for a feature, bugfix, or self-heal remediation to claim a slice in the Dedicated Worktree Map and branch from origin/main.
---

# Stage 1: Isolate — Dedicated Worktree Map

The base checkout stays read-only on `main`. All edits happen in a registered worktree.

## Layout
```text
.havcon-worktrees/<repo>/
├── registry.json     # slice -> {branch, path, harness, owned_paths, status, rtie_verdict}
├── registry.lock     # POSIX fcntl.flock target; hold LOCK_EX for every read-modify-write
└── <slice>/          # git worktree for feat/<slice>
```
Add `.havcon-worktrees/` to `.git/info/exclude`.

## Steps
1. `git fetch origin && gh pr list --state open`; abort if an open PR already covers the slice.
2. Take `fcntl.flock(registry.lock, LOCK_EX)`, load `registry.json`, and reject the claim if its `owned_paths` intersect any active entry. Release the lock after writing.
3. Claim, create the worktree, and print Stage 7 lessons for these paths in one step:
   ```bash
   python -m factory.cli isolate <slice> --owned <path>... --harness <builder>
   ```
   This takes the lock, rejects overlaps and unapproved protected paths, then runs `git worktree add .havcon-worktrees/<repo>/<slice> -b feat/<slice> origin/main`.
   ```json
   {"slice": "<slice>", "branch": "feat/<slice>", "builder_harness": "claude-code",
    "owned_paths": ["src/services/billing/"], "status": "building", "rtie_verdict": null}
   ```
4. Edit only `owned_paths`. Touching another slice's paths or protected paths (`.github/`, `manifests/overlays/prod*`, `sql/`) requires a new claim.
5. Reuse an existing entry for the same slice after `git rebase origin/main`. Use `--force-with-lease` only on your own branch.

## `worktree gc`
`python -m factory.cli gc --remove-worktrees` does this; it detects squash merges via `gh pr view`. Manually: `git worktree remove <path>`, `git branch -d feat/<slice>`, `git worktree prune`, then delete the registry entry under the lock. Entries whose branch is merged into `origin/main` or idle >7 days are gc candidates.
