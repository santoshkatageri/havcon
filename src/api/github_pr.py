import subprocess
from pathlib import Path
from typing import Any

from github import Github, GithubException

from src.config import settings
from src.remediation import manifest_path, merge_changes_into_manifest, unified_diff


def _patched_manifest(proposal: dict[str, Any], current: str) -> str:
    rem = proposal["remediation"]
    return merge_changes_into_manifest(current, proposal["deployment_name"], rem["container"], rem["changes"])


def _dry_run_pr(proposal: dict[str, Any], path: str) -> str:
    """No GitHub credentials: render the would-be PR diff from a local GitOps checkout."""
    root = Path(settings.havcon_gitops_local_dir)
    if not settings.havcon_gitops_local_dir or not (root / path).is_file():
        raise ValueError(f"Dry-run PR needs HAVCON_GITOPS_LOCAL_DIR containing {path}")
    before = (root / path).read_text()
    after = _patched_manifest(proposal, before)
    proposed = root / f"{path}.proposed"
    proposed.write_text(after)
    print(f"DRY-RUN GitOps PR for {path}:\n{unified_diff(before, after, path)}")
    return f"dry-run://{proposed}"


def push_remediation(proposal: dict[str, Any]) -> str:
    """Commit the fix into the local GitOps checkout and push the checked-out branch."""
    rem = proposal["remediation"]
    path = manifest_path(proposal["namespace"], proposal["deployment_name"])
    root = Path(settings.havcon_gitops_local_dir)
    if not (root / path).is_file():
        raise ValueError(f"GitOps checkout {root} has no {path}")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()

    git("pull", "--rebase", "--autostash")
    target = root / path
    target.write_text(_patched_manifest(proposal, target.read_text()))
    git("add", path)
    git("-c", "user.name=HavCon", "-c", "user.email=havcon@users.noreply.github.com", "commit", "-m",
        f"fix(havcon): {rem['summary']} ({proposal['namespace']}/{proposal['deployment_name']})")
    git("push", "origin", "HEAD")
    return git("rev-parse", "--short", "HEAD")


def create_gitops_remediation_pr(proposal: dict[str, Any], approved_by: str) -> str:
    rem = proposal.get("remediation") or {}
    if not rem.get("changes"):
        raise ValueError("Proposal has no automatic change to commit.")

    # Validate the target path before anything is created in the repo.
    path = manifest_path(proposal["namespace"], proposal["deployment_name"])

    if settings.havcon_dry_run or not (settings.github_token and settings.github_repo):
        return _dry_run_pr(proposal, path)

    repo = Github(settings.github_token).get_repo(settings.github_repo)
    try:
        contents = repo.get_contents(path, ref=settings.github_base_branch)
    except GithubException as exc:
        if exc.status == 404:
            raise ValueError(f"No manifest at {path} in {settings.github_repo}; cannot patch it.") from exc
        raise
    updated = _patched_manifest(proposal, contents.decoded_content.decode("utf-8"))

    base_ref = repo.get_git_ref(f"heads/{settings.github_base_branch}")
    branch = f"havcon/fix-{proposal['namespace']}-{proposal['deployment_name']}-{proposal['thread_id']}"
    repo.create_git_ref(ref=f"refs/heads/{branch}", sha=base_ref.object.sha)
    title = f"{proposal['namespace']}/{proposal['deployment_name']}"
    repo.update_file(
        path=path,
        message=f"fix(havcon): {proposal.get('reason', 'remediate')} {title}",
        content=updated,
        sha=contents.sha,
        branch=branch,
    )
    savings = proposal["estimated_monthly_savings"]
    pr = repo.create_pull(
        title=f"[HavCon] {rem['summary']} ({title})",
        body=(
            "### Automated DevOps + FinOps Remediation\n"
            f"- **Approved By:** `{approved_by}`\n"
            f"- **Incident:** `{proposal.get('reason', '')}`\n"
            f"- **Monthly cost impact:** `{'-' if savings >= 0 else '+'}${abs(savings):.2f}`\n"
            f"- **Cause:** `{rem.get('cause') or 'unknown'}`"
        ),
        head=branch,
        base=settings.github_base_branch,
    )
    return pr.html_url
