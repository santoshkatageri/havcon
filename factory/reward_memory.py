"""Stage 7 (`14-rl-feedback-loop`): verifiable rewards, Reflexion lessons, and harness-pair routing."""

from __future__ import annotations

import fcntl
import math
import random
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, Field

from factory.worktree_map import Finding, WorkspaceSpec, atomic_write, locked, paths_overlap

TOKEN_BASELINE = 200_000  # tokens for a typical slice; 2x baseline scores -1 on efficiency
LOC_CAP = 400
WEIGHTS = {"ci": 0.30, "rtie": 0.30, "loc": 0.15, "blockers": 0.10, "tokens": 0.15}
RECURRENCE_PENALTY = 0.5
ESCALATION_PENALTY = 0.5  # still BLOCKER after the last RTIE round; keeps such runs negative


def _clip(value: float) -> float:
    return max(-1.0, min(1.0, value))


def compute_reward(
    round1_ci_pass: bool, round1_rtie_pass: bool, loc_delta: int, blockers: int, tokens_used: int,
    recurrence_24h: bool = False, escalated: bool = False,
) -> float:
    """Weighted mean of per-signal scores in [-1, 1]. `loc_delta` is changed LoC minus the 400 cap."""
    scores = {
        "ci": 1.0 if round1_ci_pass else -1.0,
        "rtie": 1.0 if round1_rtie_pass else -1.0,
        "loc": 1.0 if loc_delta <= 0 else _clip(1.0 - 2.0 * loc_delta / LOC_CAP),
        "blockers": _clip(1.0 - 0.5 * blockers),
        "tokens": _clip(1.0 - tokens_used / TOKEN_BASELINE),
    }
    reward = sum(WEIGHTS[k] * v for k, v in scores.items())
    reward -= (RECURRENCE_PENALTY if recurrence_24h else 0.0) + (ESCALATION_PENALTY if escalated else 0.0)
    return round(_clip(reward), 4)


class TrajectoryRecord(BaseModel):
    slice_id: str
    builder: str
    enforcer: str
    verified_head_sha: str | None = None
    outcome: str | None = None
    context: str = "default"  # contextual-bandit key, e.g. top-level owned dir
    owned_paths: list[str]
    reward: float = Field(ge=-1.0, le=1.0)
    rtie_rounds: int = Field(ge=0)
    blockers: list[Finding] = Field(default_factory=list)
    tokens_used: int = Field(ge=0)
    usd: float = Field(default=0.0, ge=0.0)
    pr_url: str | None = None
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ReflexionLesson(BaseModel):
    rule: str  # "[vector] message", injected verbatim into the Stage 2 prompt
    owned_paths: list[str]
    source_slice: str
    hits: int = 1
    last_seen: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Execution(BaseModel):
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    workflow: str
    pr_url: str | None = None
    conclusion: str
    reward: int = Field(ge=-1, le=1)
    completed_at: datetime
    lesson: str | None = None
    trusted: bool = False  # produced by the configured workflow; legacy records stay audit-only


class RlMemory(BaseModel):
    github_repo: str | None = None
    github_workflow: str | None = None  # only this checked-in workflow may promote lessons or routing
    executions: dict[str, Execution] = Field(default_factory=dict)
    # attempt key -> names of stable upstream fields that a rejected duplicate payload disagreed on
    execution_conflicts: dict[str, list[str]] = Field(default_factory=dict)
    trajectories: list[TrajectoryRecord] = Field(default_factory=list)
    lessons: list[ReflexionLesson] = Field(default_factory=list)


class RewardStore(Protocol):
    """Storage seam. JsonRewardStore is the default; a pgvector store would rank lessons by embedding."""

    def read(self) -> RlMemory: ...

    def transaction(self) -> AbstractContextManager[RlMemory]: ...


class JsonRewardStore:
    def __init__(self, spec: WorkspaceSpec) -> None:
        self.path = spec.root / "rl_memory.json"
        self.lock_path = spec.root / "rl_memory.lock"

    def _load(self) -> RlMemory:
        return RlMemory.model_validate_json(self.path.read_text()) if self.path.exists() else RlMemory()

    def read(self) -> RlMemory:
        with locked(self.lock_path, fcntl.LOCK_SH):
            return self._load()

    @contextmanager
    def transaction(self) -> Iterator[RlMemory]:
        with locked(self.lock_path, fcntl.LOCK_EX):
            memory = self._load()
            yield memory
            atomic_write(self.path, memory.model_dump_json(indent=2) + "\n")


def record_trajectory(store: RewardStore, record: TrajectoryRecord) -> TrajectoryRecord:
    """Append the run; on negative reward, turn each blocker into (or reinforce) a lesson."""
    with store.transaction() as memory:
        memory.trajectories.append(record)
        rules = dict.fromkeys(f"[{f.vector}] {f.message}" for f in record.blockers)  # once per run
        for rule in rules if record.reward < 0 else []:
            reinforce(memory, rule, record.owned_paths, record.slice_id, record.recorded_at)
    return record


def reinforce(memory: RlMemory, rule: str, paths: list[str], source: str, when: datetime) -> None:
    match = next((x for x in memory.lessons if x.rule == rule and x.owned_paths == paths), None)
    if match:
        match.hits += 1
        match.last_seen = max(match.last_seen, when)
    else:
        memory.lessons.append(ReflexionLesson(rule=rule, owned_paths=paths, source_slice=source, last_seen=when))


def top_lessons(store: RewardStore, owned_paths: Sequence[str], limit: int = 3) -> list[ReflexionLesson]:
    """Lessons whose paths overlap `owned_paths`, most-hit first, then most recent, then rule text."""
    relevant = [x for x in store.read().lessons if any(paths_overlap(a, b) for a in owned_paths for b in x.owned_paths)]
    relevant.sort(key=lambda x: (-x.hits, -x.last_seen.timestamp(), x.rule))
    return relevant[:limit]


def routing_rewards(memory: RlMemory) -> dict[str, float]:
    """Blend local evidence with mean CI reward only for the same PR and exact commit."""
    signals: dict[tuple[str, str], list[int]] = {}
    for event in memory.executions.values():
        if event.trusted and event.pr_url and event.reward:
            signals.setdefault((event.pr_url, event.head_sha), []).append(event.reward)
    return {f"{url}@{sha}": sum(values) / len(values) for (url, sha), values in signals.items()}


def effective_reward(record: TrajectoryRecord, signals: dict[str, float]) -> float:
    ci = signals.get(f"{record.pr_url}@{record.verified_head_sha}")
    return record.reward if ci is None else (record.reward + ci) / 2


def recommend_pair(
    memory: RlMemory, candidates: Sequence[tuple[str, str]], *, context: str | None = None,
    exploration: float = 0.5, epsilon: float = 0.0, rng: random.Random | None = None,
) -> tuple[str, str]:
    """UCB1 over reward per 100k tokens; untried pairs first. `epsilon` > 0 adds random exploration."""
    if not candidates:
        raise ValueError("no candidate harness pairs")
    if epsilon and (rng or random.Random()).random() < epsilon:
        return (rng or random.Random()).choice(list(candidates))
    runs = [t for t in memory.trajectories if context is None or t.context == context] or memory.trajectories
    total = max(len(runs), 1)
    signals = routing_rewards(memory)

    def score(pair: tuple[str, str]) -> float:
        mine = [t for t in runs if (t.builder, t.enforcer) == pair]
        if not mine:
            return math.inf
        reward = sum(effective_reward(t, signals) for t in mine) / len(mine)
        per_token = reward / max(sum(t.tokens_used for t in mine) / len(mine) / 100_000, 0.1)
        return per_token + exploration * math.sqrt(math.log(total) / len(mine))

    return max(candidates, key=score)  # max() keeps the first of equal scores: deterministic
