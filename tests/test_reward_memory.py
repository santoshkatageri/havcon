"""Offline tests for Stage 7 rewards, Reflexion lessons, bandit routing, and the rl-report/gc CLI."""

from __future__ import annotations

import itertools
import json
import random
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from factory import cli
from factory.reward_memory import (
    JsonRewardStore,
    RlMemory,
    TrajectoryRecord,
    compute_reward,
    record_trajectory,
    recommend_pair,
    top_lessons,
)
from factory.rtie import write_verdict
from factory.worktree_map import Finding, SliceRecord, WorkspaceSpec, WorktreeMap

BLOCKER = Finding(vector="gitops", path="src/billing/deploy.sh", line=1, message="imperative kubectl apply")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false")):
        git(root, "config", key, value)
    (root / "README.md").write_text("demo\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "init")
    return root


@pytest.fixture
def spec(repo: Path) -> WorkspaceSpec:
    return WorkspaceSpec(repo="demo", base_dir=repo)


def trajectory(slice_id: str, reward: float, *, pair: tuple[str, str] = ("claude-code", "codex-cli"),
               tokens: int = 100_000, owned: str = "src/billing", blockers: Sequence[Finding] = (),
               context: str = "src") -> TrajectoryRecord:
    return TrajectoryRecord(slice_id=slice_id, builder=pair[0], enforcer=pair[1], context=context,
                            owned_paths=[owned], reward=reward, rtie_rounds=1, blockers=list(blockers),
                            tokens_used=tokens)


# (a) reward bounds and lesson retrieval


def test_reward_extremes_and_bounds() -> None:
    assert compute_reward(True, True, -50, 0, 0) == 1.0
    assert compute_reward(False, False, 800, 9, 10_000_000, recurrence_24h=True) == -1.0
    grid = itertools.product([True, False], [True, False], [-400, 0, 100, 400, 5000], [0, 1, 3, 10],
                             [0, 100_000, 400_000, 10**9], [True, False])
    rewards = [compute_reward(*args) for args in grid]
    assert all(-1.0 <= r <= 1.0 for r in rewards)
    assert rewards == [compute_reward(*args) for args in itertools.product(
        [True, False], [True, False], [-400, 0, 100, 400, 5000], [0, 1, 3, 10], [0, 100_000, 400_000, 10**9],
        [True, False])]  # deterministic


def test_reward_orders_signals() -> None:
    clean = compute_reward(True, True, 0, 0, 100_000)
    assert compute_reward(False, True, 0, 0, 100_000) < clean
    assert compute_reward(True, False, 0, 1, 100_000) < clean
    assert compute_reward(True, True, 200, 0, 100_000) < clean
    assert compute_reward(True, True, 0, 0, 300_000) < clean
    assert compute_reward(True, True, 0, 0, 100_000, recurrence_24h=True) == pytest.approx(clean - 0.5)
    assert compute_reward(True, False, 0, 2, 0, escalated=True) < 0  # best possible escalated run


def test_lessons_come_from_negative_runs_and_match_paths(spec: WorkspaceSpec) -> None:
    store = JsonRewardStore(spec)
    record_trajectory(store, trajectory("ok", 0.6, blockers=[BLOCKER]))  # positive reward: no lesson
    assert top_lessons(store, ["src/billing"]) == []
    scope = Finding(vector="scope", path="*", message="512 changed LoC exceeds cap 400")
    record_trajectory(store, trajectory("b1", -0.4, blockers=[BLOCKER, scope]))
    record_trajectory(store, trajectory("b2", -0.2, blockers=[BLOCKER, BLOCKER]))  # 2 rounds, 1 hit
    lessons = top_lessons(store, ["src/billing/invoices.py"])
    assert [(x.rule, x.hits) for x in lessons] == [
        ("[gitops] imperative kubectl apply", 2),
        ("[scope] 512 changed LoC exceeds cap 400", 1),
    ]
    assert top_lessons(store, ["src/search"]) == []
    assert len(top_lessons(store, ["src"], limit=1)) == 1
    saved = json.loads((spec.root / "rl_memory.json").read_text())
    assert len(saved["trajectories"]) == 3 and len(saved["lessons"]) == 2


# (b) bandit routing


def test_bandit_prefers_higher_reward_per_token() -> None:
    a, b, c = ("claude-code", "codex-cli"), ("codex-cli", "gemini-cli"), ("gemini-cli", "claude-code")
    memory = RlMemory(trajectories=[
        *(trajectory(f"a{i}", 0.8, pair=a, tokens=100_000) for i in range(5)),
        *(trajectory(f"b{i}", 0.2, pair=b, tokens=100_000) for i in range(5)),
    ])
    assert recommend_pair(memory, [a, b], exploration=0) == a
    assert recommend_pair(memory, [b, a], exploration=0) == a
    assert recommend_pair(memory, [a, b, c], exploration=0) == c  # untried pairs are explored first
    cheap = RlMemory(trajectories=[trajectory("x", 0.5, pair=a, tokens=400_000),
                                   trajectory("y", 0.5, pair=b, tokens=50_000)])
    assert recommend_pair(cheap, [a, b], exploration=0) == b  # same reward, fewer tokens


def test_bandit_context_and_seeded_exploration() -> None:
    a, b = ("claude-code", "codex-cli"), ("codex-cli", "gemini-cli")
    memory = RlMemory(trajectories=[trajectory("ui", 0.9, pair=a, context="web"),
                                    trajectory("ui2", -0.5, pair=b, context="web"),
                                    trajectory("api", -0.5, pair=a, context="src"),
                                    trajectory("api2", 0.9, pair=b, context="src")])
    assert recommend_pair(memory, [a, b], context="web", exploration=0) == a
    assert recommend_pair(memory, [a, b], context="src", exploration=0) == b
    picks = [recommend_pair(memory, [a, b], epsilon=1.0, rng=random.Random(7)) for _ in range(3)]
    assert picks == [recommend_pair(memory, [a, b], epsilon=1.0, rng=random.Random(7)) for _ in range(3)]
    with pytest.raises(ValueError):
        recommend_pair(memory, [])


# CLI: rl-report, isolate lessons, gc squash-merge detection


def test_cli_rl_report_and_isolate_lessons(spec: WorkspaceSpec, capsys: pytest.CaptureFixture[str]) -> None:
    store = JsonRewardStore(spec)
    record_trajectory(store, trajectory("a", -0.5, blockers=[BLOCKER]))
    record_trajectory(store, trajectory("b", 0.5))
    base = ["--base-dir", str(spec.base_dir), "--json"]
    assert cli.main([*base, "rl-report"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["pairs"] == {"claude-code->codex-cli": {"runs": 2, "mean_reward": 0.0}}
    assert cli.main([*base, "isolate", "billing", "--owned", "src/billing", "--harness", "c", "--no-git"]) == 0
    assert json.loads(capsys.readouterr().out)["lessons"] == ["[gitops] imperative kubectl apply"]


def test_cli_gc_detects_squash_merge_via_gh(spec: WorkspaceSpec, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text('#!/bin/sh\n[ "$3" = "7" ] && echo MERGED || echo OPEN\n')
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    wm = WorktreeMap(spec)
    for sid, pr in (("squashed", 7), ("open", 8)):
        wm.claim(SliceRecord(slice_id=sid, branch=f"feat/{sid}", path="/x", builder_harness="c",
                             owned_paths=[f"src/{sid}"], pr_number=pr))
        write_verdict(wm, sid, head="f" * 40, findings=[])
    base = ["--base-dir", str(spec.base_dir), "--json"]
    assert cli.main([*base, "gc", "--base", "main", "--no-gh"]) == 0
    assert json.loads(capsys.readouterr().out) == {"removed": []}
    assert cli.main([*base, "gc", "--base", "main"]) == 0
    assert json.loads(capsys.readouterr().out) == {"removed": ["squashed"]}
