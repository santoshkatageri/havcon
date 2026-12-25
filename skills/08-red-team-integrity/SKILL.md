---
name: 08-red-team-integrity
description: Use after Stage 3 evidence and before opening any PR to run the Red-Team Integrity Enforcer (RTIE), an adversarial review from a different harness that writes a SHA-pinned PASS or BLOCKER verdict.
---

# Stage 4: Enforce — Red-Team Integrity Enforcer (RTIE)

RTIE tries to break the slice. It does not fix code.

## Separation
- `enforcer_harness != builder_harness` (from `registry.json`). A Claude Code build is enforced by Codex CLI, Gemini CLI, or another harness, and the reverse.
- **Blind context:** read only `git diff origin/main...HEAD`, the slice's `registry.json` entry, `docs/02-architecture.md`, `docs/03-program-design.md`, and Stage 3 logs. No builder chat, plans, or self-assessment.

## Attack Vectors
1. **GitOps Purity:** BLOCKER on imperative `kubectl apply|patch|delete`, `docker compose up`, `gcloud ... create|update|delete`, or `psql` writes in runtime code or scripts, and on floating refs (`@main`, `@master`, `:latest`, unpinned actions or images).
   Use infrastructure as code for all cloud resources. Default to Terraform. When the user chooses OpenTofu or Pulumi, record that choice explicitly. Use one tool per state and review any migration separately. Never mutate resources with cloud CLIs. Administrators may apply a reviewed saved plan, including state bootstrap. Run operations through `ship-boring-ops` or an approved equivalent.
   The static scan is deny-only: it flags recognizable IaC mutations (Terraform, OpenTofu, Pulumi) and never authorizes or exempts an apply, whatever tool is chosen. External GitOps release policy must verify a protected merge and environment, a scoped runtime identity, pinned and independently reviewed wrappers and actions, and the exact reviewed plan. Treat any execution that policy cannot verify as a release hold pending independent ops review.

2. **Worktree & Scope:** HEAD lives in `.havcon-worktrees/<repo>/<slice>`; every changed path is inside `owned_paths`; no protected path touched without a claim; changed LoC ≤ ~400 excluding locks, fixtures, and goldens.
3. **Security & Tenant Isolation:** KMS encrypt/decrypt binds tenant `aad`; outbound fetches pass SSRF guards (no private/link-local/metadata IPs); tenant tables enforce RLS; no raw secrets, tokens, or keys in diff or logs.
4. **Test Falsifiability:** Reject tautological tests (asserting mocks against themselves, `assert True`, snapshot-of-output-as-oracle). Mutate one changed line per core function, rerun the suite, and require a failure.
5. **Token/Prose Hygiene:** Docs, comments, and commit text follow `/13-token-hygiene`; no filler, no dead code, no debug prints.

## Verdict
Under `registry.lock`, write to the slice entry:
```json
"rtie_verdict": {
  "status": "PASS",
  "verified_head_sha": "<git rev-parse HEAD>",
  "enforcer_harness": "codex-cli",
  "round": 1,
  "findings": []
}
```
- `status` is `PASS` only with zero BLOCKER findings. Each finding names vector, file:line, and failure scenario.
- Any new commit invalidates the verdict; `verified_head_sha` must equal `git rev-parse HEAD` at ship time.
- **BLOCKER:** return findings to Stage 2. Max 2 revision rounds; after round 2 still BLOCKER, set `status: "BLOCKER"`, stop, and escalate to a human.
