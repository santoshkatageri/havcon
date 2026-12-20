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
   Use infrastructure as code for all cloud resources. Default to Terraform. When the user chooses OpenTofu or Pulumi, set HAVCON_IAC_TOOL in the deployment job’s env to opentofu or pulumi. Use one tool per state and review any migration separately. Never mutate resources with cloud CLIs. Administrators may apply reviewed saved infrastructure plans, including state bootstrap. Automated releases require a reviewed merge to main and a protected GitHub production environment. Generate and apply the same saved plan in consecutive steps of that job.
   Check the literal job environment value against the two consecutive release steps.

   | HAVCON_IAC_TOOL | Plan | Apply |
   | --- | --- | --- |
   | unset or `terraform` | `terraform plan -input=false -out=release.tfplan` | `terraform apply -input=false release.tfplan` |
   | `opentofu` | `tofu plan -input=false -out=release.tfplan` | `tofu apply -input=false release.tfplan` |
   | `pulumi` | `pulumi preview --save-plan release.json` | `pulumi up --yes --plan release.json` |

   Pulumi marks saved plans experimental. Verify support in the selected CLI version. Inspect wrappers and reusable actions separately because the static check only recognizes literal commands.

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
