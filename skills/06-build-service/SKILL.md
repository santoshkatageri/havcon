---
name: 06-build-service
description: Use when implementing a vertical slice or bugfix to enforce clean service-layer boundaries, pinned adapters, and project stack constraints.
---

# Stage 2: Build — Service-Layer & Contract Implementation

Build strictly against `docs/03-program-design.md` and repository stack rules, inside the Stage 1 worktree and its `owned_paths`.

## Rules
- **Thin Entrypoints:** FastAPI routers, CLI commands, and React components only validate input, check auth, and call `services/`.
- **Normalized Adapters:** Isolate external HTTP/LLM/cloud SDK calls inside `adapters/` behind typed interfaces; never leak raw vendor payloads into domain logic.
- **Deterministic Offline Tests:** Provide fixture-backed stubs so `pytest` / unit tests run without network access or live credentials.
- **Pinned Dependencies:** Pin images by digest or semver tag and actions by SHA; never `:latest` or `@main`.
- **Subagent Delegation:** When the harness supports it, delegate read-only search to an `Explore` subagent and test authoring to a test-writer subagent; keep the main context on the slice contract.
