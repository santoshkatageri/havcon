---
name: 13-token-hygiene
description: Use at every stage when context, logs, diffs, or agent output grow large, to compress what goes into and comes out of model context without losing facts.
---

# Cross-Stage: Token Hygiene

Spend tokens on facts, not filler.

## Output: Ultra-Terse Mode (Caveman)
- Agent-to-agent and status output: drop articles, hedges, and pleasantries; keep identifiers, paths, numbers, and commands exact.
- Human-facing PR bodies and docs still follow `/09-ship-pr` prose rules: terse, complete sentences.

## Input: Diff & Context Compaction (Ponytail)
- Feed reviewers `git diff --stat` first, then hunks for files that matter; skip lockfiles, generated code, and goldens.
- Prefer `-U3` context over full files; read file regions by line range.
- Summarize closed sub-tasks into one line each before starting the next.

## Logs: Compression (Headroom / Context-Mode)
- Route large tool output (test logs, `kubectl logs`, traces) through Context-Mode or the Headroom gateway so only failures, stack traces, and counts enter context.
- Keep raw logs on disk under `.havcon-worktrees/<repo>/.evidence/<slice>/`; pass paths, not contents.

## Budget Check
Record tokens in/out per stage in the registry entry so `/14-rl-feedback-loop` can score token efficiency.
