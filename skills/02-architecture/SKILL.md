---
name: 02-architecture
description: Use after product alignment to define system boundaries, data models, component contracts, security key handling, and operational constraints in docs/02-architecture.md.
---

# Stage 0: Align — System Architecture Alignment

Create or update `docs/02-architecture.md` grounded in `docs/01-product.md`.

## Required Sections
1. **System Boundaries & Topology:** Runtime components (web, API, worker, scheduler, database, reverse proxy) and network flow.
2. **Data Models & Durable State:** Tables, queues (`pgmq`), indexes, and retention rules.
3. **Component & External Provider Contracts:** Normalized request/response boundaries and failure modes.
4. **Security, Identity & Cost Constraints:** Secret management, envelope encryption (KMS), rate limits, and availability trade-offs.
