---
name: 00-brownfield-recon
description: Use when onboarding Havcon onto an existing, forked, or legacy codebase before planning changes, to map current architecture, hotspots, global state risks, and characterization test seams.
---

# Stage 0: Align — Brownfield & Forked Codebase Recon

Run this read-only discovery pass before creating `docs/01-product.md`, `docs/03-program-design.md`, or `docs/04-slices.md` in an existing or forked repository.

## Steps
1. **Map Real Entrypoints & Dependencies:** Inspect package manifests, CLI entrypoints, build files, Dockerfiles, and CI configs. Record exact run, lint, and test commands in `docs/00-brownfield-map.md`.
2. **Identify Hotspots & Global State Risks:** Inspect recent commit churn (`git log -n 50 --name-only`) and flag tightly coupled modules, `os.environ` mutations, synchronous blocking I/O, or missing test coverage.
3. **Define Strangler / Adapter Seams:** Identify where new multi-tenant application code (`services/`, `adapters/`, `apps/`) will wrap existing modules without invasive edits to upstream files.
4. **Mandate Characterization Tests First (Slice 0):** Require Slice 0 to add golden-master or fixture-based tests locking down existing outputs around any legacy/upstream module scheduled for wrapping or modification.
