---
name: 08-ship-pr
description: Use when a vertical slice or self-heal fix is verified and ready to commit, clean up AI-generated prose, open a focused pull request with evidence, and resolve review comments.
---

# Ship Pull Request & Prose Hygiene

## 1. Inline Prose Cleanup (No Separate `/unslop` Skill Needed)
Before committing or opening a PR, rewrite commit messages, PR titles, PR bodies, and doc updates for a human engineer:
- Strip AI filler ("delve", "tapestry", "testament", "comprehensive", "seamlessly", "crucial", "it's important to note").
- Lead with concrete facts: what changed, why, and the exact verification commands/results.
- Keep commit messages imperative and scoped (`feat:`, `fix:`, `docs:`, `test:`).

## 2. Open Focused PR with Evidence
- Verify `git diff --stat` stays within the single vertical slice (~200–400 LoC excluding locks/fixtures/goldens).
- Push branch and open PR via `gh pr create` attaching exact test/lint/build command outputs and before/after proof.
- Resolve all CI and automated review findings. Never auto-merge `main` or `HAVCON_PROD=1` changes without explicit human approval.
