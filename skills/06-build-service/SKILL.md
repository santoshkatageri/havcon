---
name: 06-build-service
description: Use when implementing a vertical slice or bugfix to enforce clean service-layer boundaries, pinned adapters, and project stack constraints.
---

# Service-Layer & Contract Implementation

Build strictly against `docs/03-program-design.md` and repository stack rules.

## Rules
- **Thin Entrypoints:** FastAPI routers, CLI commands, and React components only validate input, check auth, and call `services/`.
- **Normalized Adapters:** Isolate external HTTP/LLM/cloud SDK calls inside `adapters/` behind typed interfaces; never leak raw vendor payloads into domain logic.
- **Deterministic Offline Tests:** Provide fixture-backed stubs so `pytest` / unit tests run without network access or live credentials.
