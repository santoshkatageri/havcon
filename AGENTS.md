# Havcon — Agentic Software Delivery Platform Rules

Havcon rests on three pillars: an **Autonomous Software Factory**, a **Harness- & Model-Agnostic Ecosystem**, and a **Self-Healing AI-Ready IDP**. Work moves through a 7-stage pipeline backed by 15 skills (`skills/00`–`14`).

## Axiom 0: GitOps
- Git is the sole source of truth. Agents never mutate clusters, VMs, or databases directly; changes flow PR -> CI/Policy Gates -> GitOps/Deploy.
- Use infrastructure as code for all cloud resources. Default to Terraform. When the user chooses OpenTofu or Pulumi, record that choice explicitly. Use one tool per state and review any migration separately. Never mutate resources with cloud CLIs. Administrators may apply a reviewed saved plan, including state bootstrap. Run operations through `ship-boring-ops` or an approved equivalent. The static scan only flags; it never authorizes an apply. External GitOps release policy must verify a protected merge and environment, a scoped runtime identity, pinned and independently reviewed wrappers and actions, and the exact reviewed plan. Any execution it cannot verify is a release hold pending independent ops review.
- No floating references: pin images by digest or semver tag and actions by SHA; never `@main` or `:latest`.
- Product code lives in separate repos (e.g., `aeosight`) that consume Havcon skills, MCP configs, and reusable CI workflows.

## Stage 0: Align (`/00`–`/04`)
- Existing or forked repos: run `/00-brownfield-recon` first to write `docs/00-brownfield-map.md`; Slice 0 adds characterization tests before legacy modules are wrapped.
- Every feature: `docs/01-product.md` (`/01-product-spec`), `docs/02-architecture.md` (`/02-architecture`), `docs/03-program-design.md` (`/03-program-design`), `docs/04-slices.md` (`/04-vertical-slice`, ~200–400 LoC vertical slices).
- Merge `docs/00`–`04` into `main` before any Stage 1 worktree branches off.

## Stage 1: Isolate (`/05-isolate-worktree`)
- Claim the slice in `.havcon-worktrees/<repo>/registry.json` under `fcntl.flock` on `registry.lock`; `owned_paths` must not overlap active claims.
- Base checkout stays read-only on `main`. One worktree and branch per slice: `git worktree add .havcon-worktrees/<repo>/<slice> -b feat/<slice> origin/main`.

## Stage 2: Build (`/06-build-service`)
- Follow `docs/03-program-design.md` strictly. Thin routes and views; domain rules in services; vendors behind typed adapters.
- Delegate search and test-writing to native subagents when the harness supports them.

## Stage 3: Prove (`/07-prove-evidence`)
- Lint, typecheck, unit/integration tests with network mocked, `git diff --check`, and Playwright MCP headless proof for UI/API changes. Capture side-by-side before and after results for every functional, UI, or performance improvement. Include them in the PR.

## Stage 4: Enforce (`/08-red-team-integrity`)
- RTIE runs on a different harness than the builder, with blind context, across five vectors: GitOps purity, worktree & scope, security & tenant isolation, test falsifiability, token/prose hygiene.
- Writes a SHA-pinned `rtie_verdict` to `registry.json`. Max 2 revision rounds, then escalate to a human.

## Stage 5: Ship (`/09-ship-pr`)
- No PR without `rtie_verdict.status == "PASS"` and `verified_head_sha == git rev-parse HEAD`.
- One focused PR per slice or incident, evidence attached, prose cleaned. Never auto-merge `main` or `HAVCON_PROD=1` changes without explicit human approval.

## Stage 6: Operate (`/10`–`/12`)
- `/10-incident-triage`: read-only K8s, Docker Compose `/healthz`, and queue triage; start with `python -m src.workflows.watcher --once`.
- `/11-self-heal-pr`: remediation PRs through Stages 1–5 with incident ID, blast radius, and rollback plan.
- `/12-finops-rightsize`: OpenCost and token-spend optimizations via PR.

## Stage 7: Learn & Evolve (`/13`, `/14`)
- `/13-token-hygiene` applies at every stage: terse output, compacted diffs, compressed logs.
- `/14-rl-feedback-loop` scores each run from verifiable signals and updates `pgvector` Reflexion guardrails and harness routing by PR.
