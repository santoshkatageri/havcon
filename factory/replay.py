"""Replay sanitized deployment observations without contacting a provider."""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class AttemptKey:
    scope: str
    repository: str
    workflow: str
    run: str
    attempt: int


@dataclass(frozen=True)
class Attempt:
    key: AttemptKey
    stage: str
    outcome: str


@dataclass(frozen=True)
class Probe:
    key: AttemptKey
    healthy: bool


class Replay:
    def __init__(self) -> None:
        self._attempts: dict[AttemptKey, Attempt] = {}
        self._probes: set[Probe] = set()
        self._conflicts: set[AttemptKey] = set()

    def ingest(self, events: Iterable[Attempt | Probe]) -> int:
        """Return the number of new attempts, preserving the first accepted record."""
        added = 0
        for event in events:
            if isinstance(event, Probe):
                self._probes.add(event)
                continue
            prior = self._attempts.get(event.key)
            if prior is None:
                self._attempts[event.key] = event
                added += 1
            elif prior != event:
                self._conflicts.add(event.key)
        return added

    @property
    def attempts(self) -> tuple[Attempt, ...]:
        return tuple(self._attempts[key] for key in sorted(self._attempts))

    @property
    def probes(self) -> tuple[Probe, ...]:
        return tuple(sorted(self._probes, key=lambda probe: (probe.key, probe.healthy)))

    @property
    def conflicts(self) -> tuple[AttemptKey, ...]:
        return tuple(sorted(self._conflicts))

    def latest(self, scope: str, repository: str, workflow: str, run: str) -> Attempt | None:
        return max(
            (record for key, record in self._attempts.items()
             if (key.scope, key.repository, key.workflow, key.run) == (scope, repository, workflow, run)),
            key=lambda record: record.key.attempt,
            default=None,
        )
