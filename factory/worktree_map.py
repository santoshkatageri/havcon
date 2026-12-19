"""Dedicated Worktree Map: a flock-guarded registry of slices under .havcon-worktrees/<repo>/."""

from __future__ import annotations

import fcntl
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field, field_validator

DEFAULT_PROTECTED_PATHS = (".github", "manifests/overlays/prod", "manifests/overlays/prod-dr", "sql")
ACTIVE_STATUSES = frozenset({"building", "enforced", "shipped"})
DONE_STATUSES = frozenset({"merged", "abandoned"})
MAX_RTIE_ROUNDS = 2


class WorktreeMapError(Exception):
    """Registry operation rejected."""


class OwnershipConflictError(WorktreeMapError):
    """A claim's owned_paths overlap an active slice."""


class ProtectedPathError(WorktreeMapError):
    """A claim touches a protected path without explicit permission."""


@contextmanager
def locked(lock_path: Path, mode: int) -> Iterator[None]:
    """POSIX flock on `lock_path` (LOCK_SH or LOCK_EX), released on exit."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as lock:
        fcntl.flock(lock.fileno(), mode)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def normalize_path(raw: str) -> str:
    path = PurePosixPath(raw.strip().rstrip("/"))
    if path.is_absolute() or ".." in path.parts or str(path) in ("", "."):
        raise ValueError(f"path must be repo-relative without '..': {raw!r}")
    return str(path)


def path_within(path: str, root: str) -> bool:
    p, r = PurePosixPath(path), PurePosixPath(root)
    return p == r or r in p.parents


def paths_overlap(a: str, b: str) -> bool:
    return path_within(a, b) or path_within(b, a)


class Finding(BaseModel):
    vector: Literal["gitops", "scope", "security", "falsifiability", "hygiene"]
    path: str
    line: int | None = None
    message: str


class RtieVerdict(BaseModel):
    status: Literal["PASS", "BLOCKER"]
    verified_head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    enforcer_harness: str
    round: int = Field(default=1, ge=1, le=MAX_RTIE_ROUNDS)
    findings: list[Finding] = Field(default_factory=list)
    verified_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SliceRecord(BaseModel):
    slice_id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    branch: str
    path: str
    builder_harness: str
    owned_paths: list[str] = Field(min_length=1)
    status: Literal["building", "enforced", "shipped", "merged", "abandoned"] = "building"
    pr_number: int | None = None
    rtie_verdict: RtieVerdict | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("owned_paths")
    @classmethod
    def _normalize(cls, value: list[str]) -> list[str]:
        return sorted({normalize_path(p) for p in value})


class WorktreeRegistry(BaseModel):
    version: Literal[1] = 1
    repo: str
    slices: dict[str, SliceRecord] = Field(default_factory=dict)
    history: list[SliceRecord] = Field(default_factory=list)

    def active(self) -> list[SliceRecord]:
        return [s for _, s in sorted(self.slices.items()) if s.status in ACTIVE_STATUSES]


class WorkspaceSpec(BaseModel):
    repo: str = Field(pattern=r"^[A-Za-z0-9._-]+$")
    base_dir: Path
    protected_paths: tuple[str, ...] = DEFAULT_PROTECTED_PATHS

    @property
    def root(self) -> Path:
        return self.base_dir / ".havcon-worktrees" / self.repo


class WorktreeMap:
    """All writes take LOCK_EX on registry.lock and replace registry.json atomically."""

    def __init__(self, spec: WorkspaceSpec) -> None:
        self.spec = spec
        self.registry_path = spec.root / "registry.json"
        self.lock_path = spec.root / "registry.lock"

    def _locked(self, mode: int) -> AbstractContextManager[None]:
        return locked(self.lock_path, mode)

    def _load(self) -> WorktreeRegistry:
        if not self.registry_path.exists():
            return WorktreeRegistry(repo=self.spec.repo)
        return WorktreeRegistry.model_validate_json(self.registry_path.read_text())

    def read(self) -> WorktreeRegistry:
        with self._locked(fcntl.LOCK_SH):
            return self._load()

    @contextmanager
    def transaction(self) -> Iterator[WorktreeRegistry]:
        """Read-modify-write under LOCK_EX; saved only if the block exits without raising."""
        with self._locked(fcntl.LOCK_EX):
            registry = self._load()
            yield registry
            atomic_write(self.registry_path, registry.model_dump_json(indent=2) + "\n")

    def get(self, slice_id: str) -> SliceRecord:
        record = self.read().slices.get(slice_id)
        if record is None:
            raise WorktreeMapError(f"unknown slice: {slice_id}")
        return record

    def claim(self, record: SliceRecord, *, allow_protected: bool = False) -> SliceRecord:
        hits = [p for p in record.owned_paths if any(paths_overlap(p, g) for g in self.spec.protected_paths)]
        if hits and not allow_protected:
            raise ProtectedPathError(f"protected paths need explicit approval: {', '.join(hits)}")
        with self.transaction() as registry:
            if record.slice_id in registry.slices:
                raise WorktreeMapError(f"slice already registered: {record.slice_id}")
            for other in registry.active():
                clashes = [f"{a} <-> {b}" for a in record.owned_paths for b in other.owned_paths if paths_overlap(a, b)]
                if clashes:
                    raise OwnershipConflictError(f"{record.slice_id} overlaps {other.slice_id}: {'; '.join(clashes)}")
            registry.slices[record.slice_id] = record
        return record

    def release(self, slice_id: str) -> None:
        with self.transaction() as registry:
            registry.slices.pop(slice_id, None)

    def gc(self, is_merged: Callable[[SliceRecord], bool]) -> list[SliceRecord]:
        """Move merged or abandoned slices into history, in slice_id order."""
        removed: list[SliceRecord] = []
        with self.transaction() as registry:
            for slice_id in sorted(registry.slices):
                record = registry.slices[slice_id]
                if record.status in DONE_STATUSES or is_merged(record):
                    record.status = record.status if record.status in DONE_STATUSES else "merged"
                    removed.append(registry.slices.pop(slice_id))
            registry.history.extend(removed)
        return removed
