"""Learn from completed GitHub Actions attempts without putting remote log text in prompts."""

import json
import re
import subprocess
from collections.abc import Callable

from factory.reward_memory import Execution, RewardStore, reinforce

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


def _reviewed_pr(run: dict, repo: str) -> str | None:
    """PR URL only for a same-repository pull_request run of a checked-in workflow at the PR head SHA."""
    prs = run.get("pull_requests") or []
    head_repo = (run.get("head_repository") or {}).get("full_name", "")
    base_repo = (run.get("repository") or {}).get("full_name", "")
    if (run.get("event") != "pull_request" or len(prs) != 1
            or not str(run.get("path", "")).startswith(".github/workflows/")
            or head_repo.lower() != repo.lower() or base_repo.lower() != repo.lower()
            or (prs[0].get("head") or {}).get("sha") != run["head_sha"]):
        return None
    return f"https://github.com/{repo}/pull/{int(prs[0]['number'])}"


def sync(store: RewardStore, repo: str, gh: Callable[[list[str]], str] = github) -> int:
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][\w.-]*", repo):
        raise ValueError("Expected GitHub owner/repository")
    endpoint = f"repos/{repo}/actions/runs"
    pages = json.loads(gh(["api", "--paginate", "--slurp", f"{endpoint}?per_page=100"]))
    seen = set(store.read().executions)
    added = 0
    for page in pages:
        for latest in page["workflow_runs"]:
            run_id = int(latest["id"])
            for attempt in range(1, latest["run_attempt"] + 1):
                key = f"{repo.lower()}:{run_id}:{attempt}"  # GitHub names are case-insensitive
                if key in seen:
                    continue
                run = latest if attempt == latest["run_attempt"] else json.loads(
                    gh(["api", f"{endpoint}/{run_id}/attempts/{attempt}"]))
                if run["status"] != "completed" or not run.get("conclusion"):
                    continue
                conclusion = run["conclusion"]
                reward = {"success": 1, "failure": -1, "timed_out": -1}.get(conclusion, 0)
                rule = None
                if reward < 0:
                    args = ["run", "view", str(run_id), "--repo", repo, "--attempt", str(attempt), "--log-failed"]
                    try:
                        logs = gh(args)
                    except subprocess.CalledProcessError:
                        # Expired logs must not discard the verified conclusion or block newer runs.
                        logs = ""
                    rule = next((text for signature, text in _RULES.items() if signature in logs),
                                "Review the failed workflow step and reproduce it before retrying.")
                pr_url = _reviewed_pr(run, repo)
                record = Execution(pr_url=pr_url, head_sha=run["head_sha"], workflow=run["path"], conclusion=conclusion,
                                   completed_at=run["updated_at"], reward=reward, lesson=rule)
                with store.transaction() as memory:
                    if key in memory.executions:
                        continue
                    memory.executions[key] = record
                    if rule:
                        paths = [record.workflow]
                        if record.workflow.startswith(".github/workflows/deploy"):
                            paths.append("deploy")
                        reinforce(memory, rule, paths, key, record.completed_at)
                    added += 1
                seen.add(key)
    return added
