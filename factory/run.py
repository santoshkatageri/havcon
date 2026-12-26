"""One slice through the pipeline: isolate -> build -> prove -> enforce (<=2 rounds) -> ship -> learn."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from factory import rtie
from factory.reward_memory import RewardStore, TrajectoryRecord, compute_reward, record_trajectory, top_lessons
from factory.worktree_map import MAX_RTIE_ROUNDS, Finding, SliceRecord, WorktreeMap

PROMPT = "{prompt}"
BUILDERS = {
    "claude-code": ["claude", "-p", PROMPT, "--output-format", "json", "--permission-mode", "acceptEdits"],
    "codex-cli": ["codex", "exec", "--full-auto", PROMPT],
    "gemini-cli": ["gemini", "--yolo", "-p", PROMPT],
}
REVIEWERS = {  # read-only invocations for the adversarial Stage 4 pass
    "claude-code": ["claude", "-p", PROMPT, "--output-format", "json"],
    "codex-cli": ["codex", "exec", "--sandbox", "read-only", PROMPT],
    "gemini-cli": ["gemini", "-p", PROMPT],
}
_VERDICT = re.compile(r"^VERDICT:\s*(PASS|BLOCKER)\b(.*)$", re.MULTILINE)


@dataclass
class CommandResult:
    returncode: int
    output: str = ""
    tokens: int = 0
    usd: float = 0.0


Runner = Callable[[Sequence[str], Path], CommandResult]


def subprocess_runner(argv: Sequence[str], cwd: Path) -> CommandResult:
    proc = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, check=False)
    try:  # claude --output-format json reports usage and cost; other CLIs report nothing parseable
        data = json.loads(proc.stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return CommandResult(proc.returncode, proc.stdout + proc.stderr)
    usage = data.get("usage") or {}
    tokens = sum(v for k, v in usage.items() if k.endswith("tokens") and isinstance(v, int))
    return CommandResult(proc.returncode, str(data.get("result", proc.stdout)), tokens,
                         float(data.get("total_cost_usd") or 0.0))


@dataclass
class SliceSpec:
    slice_id: str
    goal: str
    owned_paths: list[str]
    depends_on: list[str] = field(default_factory=list)
    status: Literal["queued", "done", "blocked"] = "queued"


@dataclass
class RunConfig:
    builder: str
    enforcer: str
    test_cmd: list[str] = field(default_factory=lambda: ["python", "-m", "pytest", "-q"])
    base: str = "origin/main"
    loc_cap: int = rtie.DEFAULT_LOC_CAP
    dry_run: bool = False  # stop after the ship gate: no push, no PR
    runner: Runner = subprocess_runner


@dataclass
class RunOutcome:
    slice_id: str
    status: Literal["shipped", "verified", "blocked", "failed"]
    reward: float = 0.0
    tokens: int = 0
    usd: float = 0.0
    pr_url: str | None = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("shipped", "verified")


def isolate(wm: WorktreeMap, slice_id: str, owned: list[str], harness: str, base: str, *,
            use_git: bool = True, allow_protected: bool = False) -> SliceRecord:
    path = wm.spec.root / slice_id
    record = SliceRecord(slice_id=slice_id, branch=f"feat/{slice_id}", path=str(path),
                         builder_harness=harness, owned_paths=owned)
    wm.claim(record, allow_protected=allow_protected)
    if use_git:
        try:
            rtie.git(wm.spec.base_dir, "worktree", "add", str(path), "-b", record.branch, base)
        except subprocess.CalledProcessError:
            wm.release(slice_id)  # keep registry and git in step
            raise
    return record


def _argv(table: dict[str, list[str]], harness: str, prompt: str) -> list[str]:
    if harness not in table:
        raise ValueError(f"unknown harness {harness!r}; expected one of {sorted(table)}")
    return [prompt if arg == PROMPT else arg for arg in table[harness]]


def build_prompt(spec: SliceSpec, lessons: Sequence[str], feedback: Sequence[Finding]) -> str:
    parts = [f"Implement slice {spec.slice_id}: {spec.goal}",
             (f"Edit only these paths: {', '.join(spec.owned_paths)}. Follow docs/03-program-design.md. "
              "Add offline tests. Do not commit; the orchestrator commits.")]
    if lessons:
        parts.append("Lessons from past RTIE blockers on these paths:\n" + "\n".join(f"- {x}" for x in lessons))
    if feedback:
        parts.append("Fix these RTIE findings:\n" + "\n".join(f"- [{f.vector}] {f.path}:{f.line or '-'} {f.message}"
                                                             for f in feedback))
    return "\n\n".join(parts)


def review(cfg: RunConfig, cwd: Path, diff: str) -> tuple[list[Finding], CommandResult]:
    """Blind cross-harness review: sees only the diff and docs/02-03. No verdict line fails closed."""
    prompt = ("You are the Red-Team Integrity Enforcer. Read only this diff, docs/02-architecture.md and "
              "docs/03-program-design.md. Attack GitOps purity, scope, tenant isolation and secrets, and test "
              "falsifiability. End with one line: `VERDICT: PASS` or `VERDICT: BLOCKER <reason>`.\n\n" + diff[:60_000])
    result = cfg.runner(_argv(REVIEWERS, cfg.enforcer, prompt), cwd)
    verdicts = _VERDICT.findall(result.output)
    if result.returncode == 0 and verdicts and verdicts[-1][0] == "PASS":
        return [], result
    reason = (verdicts[-1][1].strip() if verdicts else "") or "reviewer returned no PASS verdict"
    return [Finding(vector="security", path="*", message=f"adversarial review: {reason}")], result


def _commit(cwd: Path, message: str) -> None:
    if rtie.git(cwd, "status", "--porcelain").strip():
        rtie.git(cwd, "add", "-A")
        rtie.git(cwd, "commit", "-q", "-m", message)


def run_slice(spec: SliceSpec, wm: WorktreeMap, store: RewardStore, cfg: RunConfig) -> RunOutcome:
    if cfg.builder == cfg.enforcer:
        raise rtie.IntegrityGateError("enforcer must differ from builder harness")
    lessons = [x.rule for x in top_lessons(store, spec.owned_paths)]
    if spec.slice_id not in wm.read().slices:
        isolate(wm, spec.slice_id, spec.owned_paths, cfg.builder, cfg.base)
    record = wm.get(spec.slice_id)
    cwd = Path(record.path)
    out = RunOutcome(spec.slice_id, "blocked")
    feedback: list[Finding] = []
    blockers: list[Finding] = []
    first: tuple[bool, bool] | None = None
    verdict = None
    for round_no in range(1, MAX_RTIE_ROUNDS + 1):
        built = cfg.runner(_argv(BUILDERS, cfg.builder, build_prompt(spec, lessons, feedback)), cwd)
        _commit(cwd, f"feat({spec.slice_id}): {spec.goal[:60]} (round {round_no})")
        tests = cfg.runner(cfg.test_cmd, cwd)
        ci_ok = built.returncode == 0 and tests.returncode == 0
        extra = [] if ci_ok else [Finding(vector="falsifiability", path="*", message="Stage 3 build or tests failed")]
        out.tokens, out.usd = out.tokens + built.tokens, out.usd + built.usd
        if ci_ok:
            found, reviewed = review(cfg, cwd, rtie.branch_diff(cwd, cfg.base))
            extra += found
            out.tokens, out.usd = out.tokens + reviewed.tokens, out.usd + reviewed.usd
        try:
            verdict = rtie.enforce_static(wm, spec.slice_id, base=cfg.base, loc_cap=cfg.loc_cap,
                                          enforcer_harness=cfg.enforcer, extra_findings=tuple(extra))
        except rtie.IntegrityGateError as exc:  # revision budget already spent by an earlier run
            out.detail = str(exc)
            break
        first = first or (ci_ok, verdict.status == "PASS")
        blockers += verdict.findings
        feedback = verdict.findings
        if verdict.status == "PASS":
            break
    if verdict is not None and verdict.status == "PASS":
        try:
            rtie.check_ship_gate(wm, spec.slice_id)
            out.status = "verified"
        except rtie.IntegrityGateError as exc:
            out.status, out.detail = "failed", str(exc)
        if out.status == "verified" and not cfg.dry_run:
            _ship(spec, wm, cfg, record, out, verdict.verified_head_sha)
    elif not out.detail:
        out.detail = f"RTIE BLOCKER after {MAX_RTIE_ROUNDS} rounds; escalate to a human"
    loc_delta = rtie.count_changed_loc(rtie.branch_diff(cwd, cfg.base)) - cfg.loc_cap
    ci1, rtie1 = first or (False, False)
    escalated = verdict is None or verdict.status != "PASS"
    out.reward = compute_reward(ci1, rtie1, loc_delta, len(blockers), out.tokens, escalated=escalated)
    if out.status == "failed":
        out.reward = min(out.reward, -0.5)
        blockers.append(Finding(vector="gitops", path="*", message="Verify the ship gate, push and PR result before retrying."))
    record_trajectory(store, TrajectoryRecord(
        verified_head_sha=verdict.verified_head_sha if verdict else None, outcome=out.status,
        slice_id=spec.slice_id, builder=cfg.builder, enforcer=cfg.enforcer, context=spec.owned_paths[0].split("/")[0],
        owned_paths=record.owned_paths, reward=out.reward, rtie_rounds=verdict.round if verdict else 0,
        blockers=blockers, tokens_used=out.tokens, usd=out.usd, pr_url=out.pr_url))
    return out


def _ship(spec: SliceSpec, wm: WorktreeMap, cfg: RunConfig, record: SliceRecord, out: RunOutcome, sha: str) -> None:
    cwd = Path(record.path)
    body = (f"Slice `{spec.slice_id}`: {spec.goal}\n\nRTIE PASS by `{cfg.enforcer}` at `{sha}`; "
            f"built by `{cfg.builder}`. Stage 3: `{' '.join(cfg.test_cmd)}` passed.")
    steps = [["git", "push", "-u", "origin", record.branch],
             ["gh", "pr", "create", "--base", cfg.base.removeprefix("origin/"), "--head", record.branch,
              "--title", f"feat({spec.slice_id}): {spec.goal[:60]}", "--body", body]]
    for argv in steps:
        result = cfg.runner(argv, cwd)
        if result.returncode != 0:
            out.status, out.detail = "failed", f"{argv[0]} {argv[1]} failed: {result.output.strip()[-300:]}"
            return
    out.status, out.pr_url = "shipped", result.output.strip().splitlines()[-1] if result.output.strip() else None
    with wm.transaction() as registry:
        registry.slices[spec.slice_id].status = "shipped"
        if out.pr_url and (num := re.search(r"/pull/(\d+)", out.pr_url)):
            registry.slices[spec.slice_id].pr_number = int(num.group(1))
