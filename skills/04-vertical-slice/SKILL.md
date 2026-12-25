---
name: 04-vertical-slice
description: Use to break a feature into ordered, end-to-end vertical slices (~200-400 LoC each) across DB, service, API, and UI in docs/04-slices.md.
---

# Stage 0: Align — Vertical Slice Planning

Decompose the design into incremental, end-to-end vertical slices in `docs/04-slices.md`.

## Rules
- **Vertical over Horizontal:** Every slice must deliver a testable end-to-end path (migration -> stubbed/real service -> API -> UI/CLI), never an isolated DB-only or UI-only PR.
- **Size Cap:** Target 200–400 lines of changed code per PR.
- **Dependency Order:** Sequence slices from Walking Skeleton (Slice 0/1) -> Core Domain Flow -> Live External Adapters -> Edge Cases & Hardening.
- **Acceptance Check:** Define the exact CLI command or UI assertion that proves each slice works.
- **Owned Paths:** List the files/directories each slice owns so Stage 1 can partition parallel builders without overlap.
- **Merge Gate:** Merge `docs/00`–`04` into `main` before any Stage 1 worktree branches off, so every slice starts from approved contracts on `origin/main`.
