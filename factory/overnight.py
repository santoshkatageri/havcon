"""Sleepytoken mode: run queued slices from docs/04-slices.md unattended, under a USD budget and circuit breaker.

Slice format in docs/04-slices.md (fields optional except owned_paths):

    ### billing-api: Billing API skeleton
    - owned_paths: src/services/billing, tests/test_billing.py
    - depends_on: schema-v1
    - status: queued            # queued | done | blocked
    - goal: Add GET /billing/{id} backed by BillingService
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from factory.run import RunOutcome, SliceSpec
from factory.worktree_map import WorktreeRegistry, paths_overlap

_HEADING = re.compile(r"^###\s+([a-z0-9][a-z0-9._-]*)\s*:?\s*(.*)$")
_FIELD = re.compile(r"^\s*[-*]\s*(owned_paths|depends_on|status|goal)\s*:\s*(.*?)\s*(?:#.*)?$")


def parse_slices(text: str) -> list[SliceSpec]:
    specs: list[SliceSpec] = []
    for line in text.splitlines():
        if heading := _HEADING.match(line):
            specs.append(SliceSpec(slice_id=heading.group(1), goal=heading.group(2).strip(), owned_paths=[]))
        elif specs and (fld := _FIELD.match(line)):
            key, value = fld.group(1), fld.group(2)
            items = [v.strip().strip("`") for v in value.split(",") if v.strip()]
            if key == "owned_paths":
                specs[-1].owned_paths = items
            elif key == "depends_on":
                specs[-1].depends_on = items
            elif key == "status" and value in ("queued", "done", "blocked"):
                specs[-1].status = value  # type: ignore[assignment]
            elif key == "goal":
                specs[-1].goal = value
    return [s for s in specs if s.owned_paths]


def select_queue(specs: Sequence[SliceSpec], registry: WorktreeRegistry) -> list[SliceSpec]:
    """Queued slices whose dependencies are done and whose paths are disjoint from claims and each other."""
    done = {s.slice_id for s in specs if s.status == "done"}
    done |= {r.slice_id for r in registry.history if r.status == "merged"}
    taken = [p for r in registry.active() for p in r.owned_paths]
    queue: list[SliceSpec] = []
    for spec in specs:
        if spec.status != "queued" or spec.slice_id in registry.slices or not set(spec.depends_on) <= done:
            continue
        if any(paths_overlap(a, b) for a in spec.owned_paths for b in taken):
            continue
        queue.append(spec)
        taken += spec.owned_paths
    return queue


@dataclass
class OvernightReport:
    outcomes: list[RunOutcome] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    spent_usd: float = 0.0
    halted: str | None = None


def run_overnight(
    queue: Sequence[SliceSpec], execute: Callable[[SliceSpec], RunOutcome], *, max_usd: float,
    max_consecutive_failures: int = 1,
) -> OvernightReport:
    """Run slices in order. Halts before the next slice once spend reaches `max_usd` or failures trip the breaker."""
    report = OvernightReport()
    failures = 0
    for spec in queue:
        if report.spent_usd >= max_usd:
            report.halted = f"budget: spent ${report.spent_usd:.2f} of ${max_usd:.2f}"
            break
        try:
            outcome = execute(spec)
        except Exception as exc:  # noqa: BLE001 -- unattended: record it and let the breaker decide
            outcome = RunOutcome(spec.slice_id, "failed", detail=f"{type(exc).__name__}: {exc}")
        report.outcomes.append(outcome)
        report.spent_usd += outcome.usd
        failures = 0 if outcome.ok else failures + 1
        if failures >= max_consecutive_failures:
            report.halted = f"circuit breaker: {failures} consecutive failure(s), last {spec.slice_id}"
            break
    report.skipped = [s.slice_id for s in queue[len(report.outcomes):]]
    return report
