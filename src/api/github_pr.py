from pathlib import PurePosixPath
from typing import Any

from github import Github

from src.config import settings


def create_gitops_remediation_pr(proposal: dict[str, Any], approved_by: str) -> str:
    if not settings.github_token or not settings.github_repo:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPO must be configured to open a PR.")

    gh = Github(settings.github_token)
    repo = gh.get_repo(settings.github_repo)
    base_ref = repo.get_git_ref(f"heads/{settings.github_base_branch}")

    branch_name = f"kubenivarak/rightsize-{proposal['namespace']}-{proposal['deployment_name']}-{proposal['thread_id']}"
    repo.create_git_ref(ref=f"refs/heads/{branch_name}", sha=base_ref.object.sha)

    file_path = proposal["file_path"].lstrip("/")
    if settings.github_env_dir:
        prefix = settings.github_env_dir.strip("/")
        file_path = str(PurePosixPath(prefix) / file_path)

    # Block path traversal / absolute paths before writing to the GitOps repo.
    if file_path.startswith("/") or ".." in PurePosixPath(file_path).parts:
        raise ValueError(f"Unsafe file_path for GitHub PR: {file_path}")
    patch_note = (
        f"# KubeNivarak Proposed Patch (Approved by {approved_by})\n"
        f"{proposal['proposed_yaml_patch']}\n"
    )

    try:
        contents = repo.get_contents(file_path, ref=settings.github_base_branch)
        updated_content = contents.decoded_content.decode("utf-8") + "\n" + patch_note
        repo.update_file(
            path=file_path,
            message=f"chore(finops): rightsize {proposal['namespace']}/{proposal['deployment_name']}",
            content=updated_content,
            sha=contents.sha,
            branch=branch_name,
        )
    except Exception:
        repo.create_file(
            path=file_path,
            message=f"chore(finops): rightsize {proposal['namespace']}/{proposal['deployment_name']}",
            content=patch_note,
            branch=branch_name,
        )

    pr = repo.create_pull(
        title=f"[KubeNivarak] Rightsize {proposal['namespace']}/{proposal['deployment_name']} (Save ${proposal['estimated_monthly_savings']:.2f}/mo)",
        body=(
            f"### Automated DevOps + FinOps Remediation\n"
            f"- **Approved By:** `{approved_by}`\n"
            f"- **Estimated Monthly Savings:** `${proposal['estimated_monthly_savings']:.2f}/mo`\n\n"
            f"### Agent Analysis\n{proposal['analysis']}"
        ),
        head=branch_name,
        base=settings.github_base_branch,
    )
    return pr.html_url
