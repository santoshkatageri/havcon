---
name: 03-program-design
description: Use before coding a feature to specify exact types, method signatures, dependency injection seams, and stub/mock boundaries in docs/03-program-design.md.
---

# Stage 0: Align — Program Design & Seams

Create or update `docs/03-program-design.md` so multiple agents can implement slices in parallel without interface drift.

## Required Sections
1. **Module Layout:** Exact package and file paths (`domain/`, `services/`, `adapters/`, `app/`).
2. **Core Types & Schemas:** Pydantic models / TypeScript interfaces and queue message payloads.
3. **Service & Adapter Interfaces:** Explicit method signatures with typed inputs, outputs, and domain exceptions.
4. **Test Seams & Stubs:** How external APIs, LLMs, queues, and KMS are stubbed for deterministic offline tests.
