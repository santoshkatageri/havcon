# Havcon — Autonomous Software Factory & Self-Healing DevOps Rules

## Core Philosophy ("Boring Ops")
- Prefer deterministic GitOps, declarative contracts, and small vertical slices over ad-hoc scripts.
- Agents never mutate production clusters or VMs directly; all state changes flow through Git Pull Requests -> CI/Policy Gates -> GitOps/Deploy.
- Product source code lives in separate repositories (e.g., `aeosight`), consuming `havcon` skills, MCP tools, and reusable CI workflows.

<<<<<<< Updated upstream
## Phase 0: Upstream Alignment (Required Before New Feature Implementation)
Before writing implementation code in any product repo, verify or generate these four artifacts in `docs/`:
1. `docs/01-product.md` (`/01-product-spec`): Problem statement, target user, success metrics, desired behavior.
2. `docs/02-architecture.md` (`/02-architecture`): Component contracts, DB/API schemas, security & cost constraints.
3. `docs/03-program-design.md` (`/03-program-design`): Shared types, method signatures, dependency injection seams, stub boundaries.
4. `docs/04-slices.md` (`/04-vertical-slice`): Ordered end-to-end vertical slices (~200–400 LoC each). Build vertical slices, never isolated horizontal layers.
=======
## Phase 0: Alignment Before Code (Required Before Implementation)
- **Existing / Forked Repositories (Mandatory First Step):** Run `/00-brownfield-recon` to generate `docs/00-brownfield-map.md` (entrypoints, hotspots, global-state/env risks, adapter seams) and require Slice 0 to establish characterization tests before wrapping legacy modules.
- **All New Features & Products:** Verify or generate these four artifacts in `docs/`:
  1. `docs/01-product.md` (`/01-product-spec`): Problem statement, target user, success metrics, desired behavior.
  2. `docs/02-architecture.md` (`/02-architecture`): Component contracts, DB/API schemas, security & cost constraints.
  3. `docs/03-program-design.md` (`/03-program-design`): Shared types, method signatures, dependency injection seams, stub boundaries.
  4. `docs/04-slices.md` (`/04-vertical-slice`): Ordered end-to-end vertical slices (~200–400 LoC each). Build vertical slices, never isolated horizontal layers.
>>>>>>> Stashed changes

## Phase 1: Isolate (`/05-isolate-worktree`)
- Run `git fetch origin` and check open PRs (`gh pr list`) to avoid slice collisions.
- Create a sibling Git worktree and branch from `origin/main`:
  `git worktree add ../wt-<slice-name> -b feat/<slice-name> origin/main`
- Never commit directly to `main`. One worktree and branch per agent/task.

## Phase 2: Build (`/06-build-service`)
- Follow `docs/03-program-design.md` interfaces and existing project architecture strictly.
<<<<<<< Updated upstream
=======
- Wrap legacy or upstream CLI modules behind typed adapter interfaces; never import raw upstream internals directly into HTTP routes or UI views.
>>>>>>> Stashed changes
- Keep HTTP routes and UI views thin; place core domain rules and external provider adapters behind testable service interfaces.

## Phase 3: Prove (`/07-prove-evidence`)
- Run all repository lint, typecheck, unit/integration tests, and `git diff --check`.
- Capture failing-before / passing-after CLI output, API JSON responses, or Playwright UI screenshots for runtime/UI changes.

## Phase 4: Ship (`/08-ship-pr`)
- Clean commit messages, PR titles, bodies, and docs of AI filler.
- Open a focused PR mapped to one vertical slice or incident with evidence attached.
- Resolve all automated review findings before requesting human merge. Never auto-merge `main` or `HAVCON_PROD=1` changes without explicit human approval.

## Operations & Self-Healing Loop (`/09-incident-triage`, `/10-self-heal-pr`, `/11-finops-rightsize`)
- Triage alerts read-only first using `python -m src.workflows.watcher --once`, OpenTelemetry traces, and OpenCost MCP tools.
- Remediate via isolated worktree PRs referencing the incident ID, blast radius, and rollback plan.
