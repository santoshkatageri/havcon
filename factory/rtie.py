"""Stage 4 RTIE: deterministic static GitOps scan and SHA-pinned verdicts for the Stage 5 gate."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

import yaml

from factory.worktree_map import MAX_RTIE_ROUNDS, Finding, RtieVerdict, WorktreeMap, path_within

DEFAULT_LOC_CAP = 400
STATIC_ENFORCER = "havcon-static"

_FLAGS = r"(?:-{1,2}[\w.-]+(?:[=\s]+[^-\s]\S*)?\s+)*"  # e.g. "-n prod ", "--context=x "
_TF_BIN = r'(?:\b(?:terraform|tofu)(?::[\w.-]+)?|["\']?\$\{?\w+\}?["\']?)'
_IAC_APPLY = re.compile(rf"\bpulumi\s+{_FLAGS}up\b|{_TF_BIN}\s+{_FLAGS}apply\b|tf_actions_subcommand:\s*['\"]?apply\b")
# Checked on added lines of runtime files (everything except docs and tests).
IMPERATIVE_COMMANDS = (
    (re.compile(rf"\bpulumi\s+{_FLAGS}(up|destroy|import|refresh|cancel|state\s+\w+|stack\s+(?:init|rm|import))\b"),
     "imperative pulumi {0}"),
    (re.compile(rf"\bkubectl\s+{_FLAGS}(apply|edit|delete)\b"), "imperative kubectl {0}"),
    (re.compile(rf"\bdocker[\s-]compose\s+{_FLAGS}(up|exec)\b"), "imperative docker compose {0}"),
    (re.compile(r"\bgcloud\s+compute\s+(ssh)\b"), "imperative gcloud compute {0}"),
    (re.compile(r"\b(?:gcloud|aws|az|gsutil|eksctl|bq)\s+(?!(?:config|account|configure) set )(?:[^;&|\n]*?\s)?((?:add|remove|set)-iam-policy-binding|set-iam-policy|"
                r"create|update|delete|replace|deploy|enable|disable|destroy|patch|add|remove|set|put|attach|detach|"
                r"start|stop|terminate|modify|grant|revoke|bind|unbind|scale|apply|upsert|assign|publish|"
                r"run-instances|rm|cp|mv|sync|mb|rb|reset|invoke|restore|reboot|load)\b"),
     "imperative cloud command {0}"),
    (re.compile(r"""tf_actions_subcommand:\s*['"]?(apply)\b"""), "imperative Terraform action {0}"),
    (re.compile(rf"{_TF_BIN}\s+{_FLAGS}(apply|destroy|import|taint|force-unlock|state\s+(?:rm|mv|push))\b"), "imperative terraform {0}"),
)
# Checked on added lines of workflows, Dockerfiles, compose files, and manifests.
FLOATING_REFS = (
    (re.compile(r"@(main|master|HEAD)\b"), "floating ref @{0}"),
    (re.compile(r":(latest)\b"), "floating tag :{0}"),
)
DOC_GLOBS = ("*.md", "*.rst", "*.txt", "docs/*", "skills/*")
TEST_GLOBS = ("tests/*", "test_*.py", "*_test.py", "*_test.go", "*.test.ts", "*.spec.ts")
LOC_EXEMPT_GLOBS = (*TEST_GLOBS, "*.lock", "package-lock.json", "*/fixtures/*", "*/goldens/*")
PINNABLE_GLOBS = (".github/workflows/*", "Dockerfile", "*.Dockerfile", "docker-compose*.y*ml",
                  "compose*.y*ml", "manifests/*", "blueprints/*")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class IntegrityGateError(Exception):
    """Stage 5 must not ship: no PASS verdict, or HEAD moved after verification."""


@dataclass
class DiffFile:
    path: str
    added: list[tuple[int, str]] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)

    @property
    def changed_loc(self) -> int:
        """Non-blank added plus deleted lines."""
        return sum(1 for _, line in self.added if line.strip()) + sum(1 for line in self.deleted if line.strip())


def _matches(path: str, globs: tuple[str, ...]) -> bool:
    name = PurePosixPath(path).name
    return any(fnmatch(path, g) or fnmatch(name, g) for g in globs)


def parse_unified_diff(text: str) -> list[DiffFile]:
    files: list[DiffFile] = []
    current: DiffFile | None = None
    old_path, line_no, in_header = "", 0, False  # "---"/"+++" are headers only before the first hunk
    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            current, in_header = None, True
        elif in_header and raw.startswith("--- "):
            old_path = raw[4:].removeprefix("a/")
        elif in_header and raw.startswith("+++ "):
            new_path = raw[4:].removeprefix("b/")
            current = DiffFile(path=old_path if new_path == "/dev/null" else new_path)
            files.append(current)
        elif current is not None and (hunk := _HUNK.match(raw)):
            line_no, in_header = int(hunk.group(1)), False
        elif current is not None and raw.startswith("+"):
            current.added.append((line_no, raw[1:]))
            line_no += 1
        elif current is not None and raw.startswith("-"):
            current.deleted.append(raw[1:])
        elif current is not None and raw.startswith(" "):
            line_no += 1
    return files


def count_changed_loc(diff_text: str) -> int:
    return sum(d.changed_loc for d in parse_unified_diff(diff_text) if not _matches(d.path, LOC_EXEMPT_GLOBS))


_APPLY = re.compile(r"(?:terraform|tofu) apply -input=false [\w-]+\.tfplan|pulumi up --yes --plan [\w-]+\.json")
_PLAN = {
    "terraform": (re.compile(r"terraform plan -input=false -out=([\w-]+\.tfplan)"), "terraform apply -input=false "),
    "opentofu": (re.compile(r"tofu plan -input=false -out=([\w-]+\.tfplan)"), "tofu apply -input=false "),
    "pulumi": (re.compile(r"pulumi preview --save-plan ([\w-]+\.json)"), "pulumi up --yes --plan "),
}


def _protected_apply(path: str, body: str) -> bool:
    """Validate the workflow structure. Reviewers verify branch and environment protections in GitHub."""
    if not re.fullmatch(r"\.github/workflows/deploy(?:-[\w-]+)?\.ya?ml", path):
        return False
    try:
        workflow = yaml.load(body, Loader=yaml.BaseLoader)
        triggers = workflow["on"]
        if set(triggers) != {"push"} or triggers["push"]["branches"] != ["main"] or "tags" in triggers["push"]:
            return False
        approved = False
        for job in workflow["jobs"].values():
            tool = job.get("env", {}).get("HAVCON_IAC_TOOL", "terraform")
            pattern, apply_prefix = _PLAN[tool]
            plan = None
            for step in job.get("steps", []):
                command = step.get("run", "").strip()
                previous_plan, plan = plan, None
                if command and (match := pattern.fullmatch(command.splitlines()[-1].strip())):
                    if not step.get("if") and not step.get("continue-on-error"):
                        plan = (apply_prefix + match[1], step.get("working-directory"))
                if _IAC_APPLY.search(command):
                    apply = _APPLY.fullmatch(command)
                    if (job.get("environment") != "production" or not apply
                            or step.get("if") or step.get("continue-on-error")
                            or previous_plan != (command, step.get("working-directory"))):
                        return False
                    approved = True
        return approved
    except (yaml.YAMLError, KeyError, TypeError, AttributeError):
        return False


def scan_diff(
    diff_text: str,
    *,
    cwd: Path | None = None,
    loc_cap: int = DEFAULT_LOC_CAP,
    owned_paths: list[str] | None = None,
    protected_paths: tuple[str, ...] = (),
) -> list[Finding]:
    """Deterministic GitOps-purity, scope, and size findings. Every finding is a BLOCKER."""
    findings: list[Finding] = []
    for diff in parse_unified_diff(diff_text):
        path = diff.path
        owned = owned_paths is not None and any(path_within(path, o) for o in owned_paths)
        if owned_paths is not None and not owned:
            findings.append(Finding(vector="scope", path=path, message="outside owned_paths"))
        if not owned and any(path_within(path, p) for p in protected_paths):
            findings.append(Finding(vector="scope", path=path, message="protected path"))
        rules = (() if _matches(path, DOC_GLOBS + TEST_GLOBS) else IMPERATIVE_COMMANDS) + (
            FLOATING_REFS if _matches(path, PINNABLE_GLOBS) else ()
        )
        lines = diff.added
        protected = False
        if path.startswith(".github/workflows/") and (not cwd or (cwd / path).is_file()):
            # Recheck existing apply steps when only the trigger or environment changes.
            body = git(cwd, "show", f"HEAD:{path}") if cwd else "\n".join(line for _, line in lines)
            protected = _protected_apply(path, body)
            if cwd and not protected and _IAC_APPLY.search(body):
                findings.append(Finding(vector="gitops", path=path, message="unprotected IaC deployment"))
        for line_no, line in lines:
            if line.lstrip().startswith(("#", "//", "--")):
                continue
            for pattern, label in rules:
                if match := pattern.search(line):
                    if protected and _APPLY.fullmatch(line.strip().removeprefix("- ").removeprefix("run: ")):
                        continue
                    message = label.format(match.group(1))
                    findings.append(Finding(vector="gitops", path=path, line=line_no, message=message))
    if (total_loc := count_changed_loc(diff_text)) > loc_cap:
        findings.append(Finding(vector="scope", path="*", message=f"{total_loc} changed LoC exceeds cap {loc_cap}"))
    return findings


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def head_sha(cwd: Path) -> str:
    return git(cwd, "rev-parse", "HEAD").strip()


def branch_diff(cwd: Path, base: str = "origin/main") -> str:
    return git(cwd, "diff", "--unified=0", "--no-color", "--no-ext-diff", f"{base}...HEAD")


def write_verdict(
    worktrees: WorktreeMap, slice_id: str, *, head: str, findings: list[Finding],
    enforcer_harness: str = STATIC_ENFORCER,
) -> RtieVerdict:
    """Record a verdict pinned to `head`. Raises once the revision budget is spent."""
    with worktrees.transaction() as registry:
        record = registry.slices.get(slice_id)
        if record is None:
            raise IntegrityGateError(f"unknown slice: {slice_id}")
        if enforcer_harness == record.builder_harness:
            raise IntegrityGateError(f"enforcer must differ from builder harness ({enforcer_harness})")
        prior = record.rtie_verdict
        round_no = 1 if prior is None else prior.round + (prior.status == "BLOCKER")
        if round_no > MAX_RTIE_ROUNDS:
            raise IntegrityGateError(f"{slice_id}: still BLOCKER after {MAX_RTIE_ROUNDS} rounds; escalate to a human")
        verdict = RtieVerdict(
            status="BLOCKER" if findings else "PASS",
            verified_head_sha=head,
            enforcer_harness=enforcer_harness,
            round=round_no,
            findings=findings,
        )
        record.rtie_verdict = verdict
        record.status = "enforced" if verdict.status == "PASS" else "building"
    return verdict


def assert_ship_allowed(worktrees: WorktreeMap, slice_id: str, current_head_sha: str) -> RtieVerdict:
    """Stage 5 gate: PASS verdict whose verified_head_sha equals the HEAD about to ship."""
    verdict = worktrees.get(slice_id).rtie_verdict
    if verdict is None:
        raise IntegrityGateError(f"{slice_id}: no RTIE verdict; run Stage 4")
    if verdict.status != "PASS":
        raise IntegrityGateError(f"{slice_id}: RTIE status {verdict.status}")
    if verdict.verified_head_sha != current_head_sha:
        raise IntegrityGateError(
            f"{slice_id}: HEAD {current_head_sha[:12]} != verified {verdict.verified_head_sha[:12]}; re-run Stage 4"
        )
    return verdict


def enforce_static(
    worktrees: WorktreeMap, slice_id: str, *, base: str = "origin/main", loc_cap: int = DEFAULT_LOC_CAP,
    enforcer_harness: str = STATIC_ENFORCER, extra_findings: tuple[Finding, ...] = (),
) -> RtieVerdict:
    """Scan the slice branch and record the verdict; `extra_findings` come from adversarial review."""
    record = worktrees.get(slice_id)
    cwd = Path(record.path)
    findings = scan_diff(branch_diff(cwd, base), cwd=cwd, loc_cap=loc_cap, owned_paths=record.owned_paths,
                         protected_paths=worktrees.spec.protected_paths)
    return write_verdict(worktrees, slice_id, head=head_sha(cwd), findings=[*findings, *extra_findings],
                         enforcer_harness=enforcer_harness)


def check_ship_gate(worktrees: WorktreeMap, slice_id: str) -> RtieVerdict:
    """assert_ship_allowed against the worktree's HEAD, also refusing uncommitted changes."""
    cwd = Path(worktrees.get(slice_id).path)
    if git(cwd, "status", "--porcelain").strip():
        raise IntegrityGateError(f"{slice_id}: uncommitted changes after RTIE")
    return assert_ship_allowed(worktrees, slice_id, head_sha(cwd))
