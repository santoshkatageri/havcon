"""Offline tests for the Sleepytoken overnight runner and the 7-stage orchestrator."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from factory.overnight import parse_slices, run_overnight, select_queue
from factory.reward_memory import JsonRewardStore, TrajectoryRecord, compute_reward, record_trajectory, top_lessons
from factory.run import CommandResult, RunConfig, RunOutcome, SliceSpec, run_slice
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


# (c) overnight budget and circuit breaker

SLICES_MD = """
### schema-v1: Schema
- owned_paths: sql/001.sql
- status: done
### billing-api: Billing API
- owned_paths: `src/billing`, tests/test_billing.py
- depends_on: schema-v1
- goal: Add GET /billing/{id}
### billing-ui: overlaps billing-api
- owned_paths: src/billing/ui
### search: Search
- owned_paths: src/search
- depends_on: not-done
### reports: Reports
- owned_paths: src/reports
- status: queued  # comment
### notes: no paths, ignored
"""


def test_parse_and_select_disjoint_unblocked(spec: WorkspaceSpec) -> None:
    specs = parse_slices(SLICES_MD)
    assert [s.slice_id for s in specs] == ["schema-v1", "billing-api", "billing-ui", "search", "reports"]
    assert specs[1].owned_paths == ["src/billing", "tests/test_billing.py"]
    assert specs[1].goal == "Add GET /billing/{id}"
    wm = WorktreeMap(spec)
    assert [s.slice_id for s in select_queue(specs, wm.read())] == ["billing-api", "reports"]
    wm.claim(SliceRecord(slice_id="other", branch="feat/other", path="/x", builder_harness="c",
                         owned_paths=["src/reports/x.py"]))
    assert [s.slice_id for s in select_queue(specs, wm.read())] == ["billing-api"]


def _queue(n: int) -> list[SliceSpec]:
    return [SliceSpec(slice_id=f"s{i}", goal="g", owned_paths=[f"src/s{i}"]) for i in range(n)]


def test_overnight_halts_when_budget_is_spent() -> None:
    ran: list[str] = []

    def execute(s: SliceSpec) -> RunOutcome:
        ran.append(s.slice_id)
        return RunOutcome(s.slice_id, "verified", usd=6.0)

    report = run_overnight(_queue(5), execute, max_usd=10.0)
    assert ran == ["s0", "s1"]
    assert report.halted == "budget: spent $12.00 of $10.00"
    assert report.skipped == ["s2", "s3", "s4"]
    assert run_overnight(_queue(2), execute, max_usd=0).outcomes == []


@pytest.mark.parametrize("failure", ["blocked", "failed", "raise"])
def test_overnight_breaker_trips_on_first_failure(failure: str) -> None:
    def execute(s: SliceSpec) -> RunOutcome:
        if failure == "raise":
            raise RuntimeError("builder crashed")
        return RunOutcome(s.slice_id, "blocked" if failure == "blocked" else "failed")

    report = run_overnight(_queue(3), execute, max_usd=100.0)
    assert [o.slice_id for o in report.outcomes] == ["s0"]
    assert report.halted is not None and report.halted.startswith("circuit breaker: 1 consecutive")
    assert report.skipped == ["s1", "s2"]


def test_overnight_breaker_threshold_counts_consecutive_only() -> None:
    results = iter(["blocked", "verified", "blocked", "blocked", "verified"])
    report = run_overnight(_queue(5), lambda s: RunOutcome(s.slice_id, next(results)),  # type: ignore[arg-type]
                           max_usd=100.0, max_consecutive_failures=2)
    assert [o.status for o in report.outcomes] == ["blocked", "verified", "blocked", "blocked"]
    assert report.skipped == ["s4"]


# (d) orchestrator


class FakeHarness:
    """claude-code builds (writes `builds[i]` to src/billing/app.sh); codex-cli reviews; gh and push succeed."""

    def __init__(self, builds: list[str], reviews: list[str], tests_rc: int = 0) -> None:
        self.builds, self.reviews, self.tests_rc = builds, reviews, tests_rc
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], cwd: Path) -> CommandResult:
        self.calls.append(list(argv))
        if argv[0] == "claude":
            (cwd / "src" / "billing").mkdir(parents=True, exist_ok=True)
            (cwd / "src" / "billing" / "app.sh").write_text(self.builds.pop(0))
            return CommandResult(0, "done", tokens=20_000, usd=0.25)
        if argv[0] == "codex":
            return CommandResult(0, self.reviews.pop(0), tokens=5_000)
        if argv[0] == "gh":
            return CommandResult(0, "https://github.com/o/r/pull/42\n")
        if list(argv[:2]) == ["git", "push"]:
            return CommandResult(0)
        return CommandResult(self.tests_rc, "tests")

    def ran(self, tool: str) -> bool:
        return any(c[0] == tool for c in self.calls)


SLICE = SliceSpec(slice_id="billing-api", goal="Billing API", owned_paths=["src/billing"])


def _run(spec: WorkspaceSpec, harness: FakeHarness) -> tuple[RunOutcome, WorktreeMap, JsonRewardStore]:
    wm, store = WorktreeMap(spec), JsonRewardStore(spec)
    cfg = RunConfig(builder="claude-code", enforcer="codex-cli", test_cmd=["pytest"], base="main", runner=harness)
    return run_slice(SLICE, wm, store, cfg), wm, store


def test_run_blocks_pr_after_two_static_rtie_failures(spec: WorkspaceSpec) -> None:
    harness = FakeHarness(["kubectl apply -k prod\n", "kubectl -n prod delete pod x\n"],
                          ["VERDICT: PASS", "VERDICT: PASS"])
    out, wm, store = _run(spec, harness)
    assert out.status == "blocked" and "escalate" in out.detail
    assert not harness.ran("gh") and ["git", "push"] not in [c[:2] for c in harness.calls]
    verdict = wm.get("billing-api").rtie_verdict
    assert verdict is not None and (verdict.status, verdict.round) == ("BLOCKER", 2)
    assert out.reward < 0 and out.reward == compute_reward(True, False, 1 - 400, 2, 50_000, escalated=True)
    assert [x.rule for x in top_lessons(store, ["src/billing"])] == [
        "[gitops] imperative kubectl apply", "[gitops] imperative kubectl delete"]


def test_run_blocks_pr_after_two_adversarial_blockers(spec: WorkspaceSpec) -> None:
    harness = FakeHarness(["echo one\n", "echo two\n"], ["looks risky\nVERDICT: BLOCKER missing RLS", "no verdict"])
    out, _, store = _run(spec, harness)
    assert out.status == "blocked" and not harness.ran("gh")
    rules = [x.rule for x in top_lessons(store, ["src/billing"])]
    assert "[security] adversarial review: missing RLS" in rules
    assert "[security] adversarial review: reviewer returned no PASS verdict" in rules


def test_run_failing_tests_skip_review_and_block(spec: WorkspaceSpec) -> None:
    harness = FakeHarness(["echo one\n", "echo two\n"], [], tests_rc=1)
    out, _, _ = _run(spec, harness)
    assert out.status == "blocked" and not harness.ran("codex") and not harness.ran("gh")


def test_run_injects_lessons_recovers_in_round_two_and_ships(spec: WorkspaceSpec) -> None:
    record_trajectory(JsonRewardStore(spec), trajectory("old", -0.5, blockers=[BLOCKER]))
    harness = FakeHarness(["kubectl apply -k prod\n", "echo argo syncs this\n"], ["VERDICT: PASS"] * 2)
    out, wm, store = _run(spec, harness)
    assert (out.status, out.pr_url) == ("shipped", "https://github.com/o/r/pull/42")
    assert "imperative kubectl apply" in harness.calls[0][2]  # Stage 7 lesson in the round-1 prompt
    assert "src/billing/app.sh:1" in harness.calls[3][2]  # round-1 finding fed back to the builder
    gh = next(c for c in harness.calls if c[0] == "gh")
    record = wm.get("billing-api")
    assert record.rtie_verdict is not None and record.rtie_verdict.verified_head_sha in gh[-1]
    assert (record.status, record.pr_number) == ("shipped", 42)
    assert (out.tokens, out.usd) == (50_000, 0.5)  # 2 builds + 2 reviews
    last = store.read().trajectories[-1]
    assert (last.rtie_rounds, last.pr_url, last.reward) == (2, out.pr_url, out.reward)


def test_run_dry_run_stops_at_ship_gate(spec: WorkspaceSpec) -> None:
    harness = FakeHarness(["echo ok\n"], ["VERDICT: PASS"])
    wm, store = WorktreeMap(spec), JsonRewardStore(spec)
    cfg = RunConfig(builder="claude-code", enforcer="codex-cli", test_cmd=["pytest"], base="main",
                    runner=harness, dry_run=True)
    out = run_slice(SLICE, wm, store, cfg)
    assert out.status == "verified" and not harness.ran("gh")
    assert out.reward == compute_reward(True, True, 1 - 400, 0, 25_000)
