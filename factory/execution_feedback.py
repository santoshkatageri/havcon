"""Learn from completed GitHub Actions attempts without putting remote log text in prompts."""

import json
import re
import subprocess
from collections.abc import Callable

from factory.reward_memory import Execution, RewardStore, RlMemory, reinforce

_RULES = {
    "does not match any of the checksums recorded":
        "Verify provider checksums on the deployment runner platform with a read-only lock file.",
    "Permission 'run.services.create' denied":
        "Review first-service bootstrap permissions separately from the release identity.",
    "Permission 'run.services.get' denied":
        "Verify service-level read access by refreshing Terraform with the release identity.",
}


def github(args: list[str]) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, timeout=90).stdout


_WORKFLOW = re.compile(r"\.github/workflows/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.ya?ml")
_NOT_PROMOTED = ("untrusted", None)


def canonical_workflow(path: str) -> str:
    """Exact checked-in workflow file path, e.g. `.github/workflows/deploy.yml`; no traversal or nesting."""
    if not _WORKFLOW.fullmatch(path) or ".." in path:
        raise ValueError("Expected --workflow .github/workflows/<name>.yml")
    return path


_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")


def provider_workflow(path: object) -> str | None:
    """Canonical workflow file from a GitHub `run.path`, which may carry a ref suffix
    (`.github/workflows/build.yml@main`). Malformed paths return None (untrusted, audit-only).

    The suffix is stripped only for comparison/scope; it confers no trust of its own."""
    if not isinstance(path, str):
        return None
    file, sep, ref = path.partition("@")
    if sep and (not _REF.fullmatch(ref) or ".." in ref):
        return None
    try:
        return canonical_workflow(file)
    except ValueError:
        return None


def _producer(run: dict, repo: str, workflow: str | None) -> tuple[str, str | None]:
    """("pr", url) for the exact same-repo PR head, ("main", None) for a same-repo main push, else untrusted.

    Trust comes only from the explicitly configured workflow path, never from a path prefix."""
    head_repo = str((run.get("head_repository") or {}).get("full_name", ""))
    base_repo = str((run.get("repository") or {}).get("full_name", ""))
    if (not workflow or provider_workflow(run.get("path")) != workflow
            or head_repo.lower() != repo.lower() or base_repo.lower() != repo.lower()):
        return _NOT_PROMOTED
    if run.get("event") == "pull_request":
        prs = run.get("pull_requests") or []
        if len(prs) != 1 or (prs[0].get("head") or {}).get("sha") != run["head_sha"]:
            return _NOT_PROMOTED
        return "pr", f"https://github.com/{repo}/pull/{int(prs[0]['number'])}"
    if run.get("event") == "push" and run.get("head_branch") == "main":
        return "main", None
    return _NOT_PROMOTED


def _same_attempt(run: dict, run_id: int, attempt: int) -> bool:
    try:
        return int(run["id"]) == run_id and int(run["run_attempt"]) == attempt
    except (KeyError, TypeError, ValueError):
        return False


class AttemptConflict(ValueError):
    """A completed payload for an already recorded attempt disagrees on stable upstream fields."""


def _stable(head_sha: object, workflow: object, conclusion: object) -> dict[str, object]:
    # Workflow compares as the canonical file (ref suffix stripped) or else the raw audit value.
    # Timestamps are excluded: GitHub's updated_at can move without the attempt's outcome changing.
    return {"head_sha": head_sha, "workflow": provider_workflow(workflow) or str(workflow),
            "conclusion": conclusion}


def _conflicting_fields(recorded: Execution, run: dict) -> list[str]:
    old = _stable(recorded.head_sha, recorded.workflow, recorded.conclusion)
    new = _stable(run.get("head_sha"), run.get("path"), run.get("conclusion"))
    return sorted(name for name in old if old[name] != new[name])


def _note_conflict(memory: RlMemory, key: str, fields: list[str]) -> AttemptConflict:
    """Store only the key and field names (no payload values), idempotently; originals stay untouched."""
    memory.execution_conflicts[key] = sorted(set(memory.execution_conflicts.get(key, [])) | set(fields))
    return AttemptConflict(f"GitHub attempt {key} conflicts with the recorded attempt on {', '.join(fields)}")


def sync(store: RewardStore, repo: str, gh: Callable[[list[str]], str] = github) -> int:
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][\w.-]*", repo):
        raise ValueError("Expected GitHub owner/repository")
    endpoint = f"repos/{repo}/actions/runs"
    memory = store.read()
    if memory.github_repo and memory.github_repo.lower() != repo.lower():
        raise ValueError(f"Workspace memory is bound to {memory.github_repo}, not {repo}")
    try:  # a hand-edited or legacy setting that is not canonical promotes nothing
        workflow = canonical_workflow(memory.github_workflow) if memory.github_workflow else None
    except ValueError:
        workflow = None
    pages = json.loads(gh(["api", "--paginate", "--slurp", f"{endpoint}?per_page=100"]))
    seen = dict(memory.executions)
    added = 0
    for page in pages:
        for latest in page["workflow_runs"]:
            run_id = int(latest["id"])
            for attempt in range(1, latest["run_attempt"] + 1):
                key = f"{repo.lower()}:{run_id}:{attempt}"  # GitHub names are case-insensitive
                is_latest = attempt == latest["run_attempt"]
                if key in seen and not is_latest:
                    continue  # recorded past attempt: no payload delivered, so no refetch
                run = latest if is_latest else json.loads(
                    gh(["api", f"{endpoint}/{run_id}/attempts/{attempt}"]))
                if not _same_attempt(run, run_id, attempt):
                    continue  # wrong payload: store nothing, so a later exact payload still imports this key
                if run["status"] != "completed" or not run.get("conclusion"):
                    continue
                if key in seen:  # delivered duplicate: identical is a no-op, different is rejected
                    if fields := _conflicting_fields(seen[key], run):
                        with store.transaction() as memory:
                            duplicate_conflict = _note_conflict(memory, key, fields)
                        raise duplicate_conflict
                    continue
                conclusion = run["conclusion"]
                reward = {"success": 1, "failure": -1, "timed_out": -1}.get(conclusion, 0)
                kind, pr_url = _producer(run, repo, workflow)
                trusted = kind != "untrusted"
                rule = None
                if reward < 0 and trusted:  # untrusted sources are audit counts only: no log fetch
                    args = ["run", "view", str(run_id), "--repo", repo, "--attempt", str(attempt), "--log-failed"]
                    try:
                        logs = gh(args)
                    except subprocess.CalledProcessError:
                        # Expired logs must not discard the verified conclusion or block newer runs.
                        logs = ""
                    rule = next((text for signature, text in _RULES.items() if signature in logs),
                                "Review the failed workflow step and reproduce it before retrying.")
                # Trusted: canonical file path is the lesson scope. Untrusted: raw audit value.
                scope = workflow if trusted and workflow else str(run["path"])
                record = Execution(pr_url=pr_url, head_sha=run["head_sha"], workflow=scope,
                                   conclusion=conclusion, completed_at=run["updated_at"], reward=reward,
                                   lesson=rule, trusted=trusted)
                race_conflict: AttemptConflict | None = None
                with store.transaction() as memory:
                    if key in memory.executions:  # a concurrent syncer won the race
                        if fields := _conflicting_fields(memory.executions[key], run):
                            race_conflict = _note_conflict(memory, key, fields)  # same unit; original stays
                        record = memory.executions[key]
                    else:
                        memory.executions[key] = record
                        if rule:
                            paths = [record.workflow] + (["deploy"] if kind == "main" else [])
                            reinforce(memory, rule, paths, key, record.completed_at)
                        added += 1
                if race_conflict:
                    raise race_conflict
                seen[key] = record
    return added
