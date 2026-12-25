from pathlib import Path

import pytest

from factory.rtie import git, scan_diff


def diff(path: str, body: str) -> str:
    lines = body.splitlines()
    return (f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
            + "".join(f"+{line}\n" for line in lines))


@pytest.mark.parametrize("command", [
    "gcloud run services replace service.yaml", "gcloud --quiet services enable run.googleapis.com",
    "gcloud projects add-iam-policy-binding project", "gcloud run deploy app",
    "aws ec2 run-instances", "gsutil rm gs://bucket/file", "terraform state rm resource",
    "aws s3api create-bucket", "az group delete", "terraform destroy",
    "terraform apply -input=false release.tfplan",
])
def test_mutations_blocked(command: str) -> None:
    assert scan_diff(diff("scripts/release.sh", command))[0].message.startswith("imperative ")


@pytest.mark.parametrize("command", [
    "gcloud run services describe app", "aws s3api list-buckets", "az group show",
    "terraform plan -out=release.tfplan", "gcloud config set project test",
])
def test_checks_allowed(command: str) -> None:
    assert not scan_diff(diff("scripts/check.sh", command))


PATH = ".github/workflows/deploy-cloudrun.yml"
WORKFLOW = """on:
  push:
    branches: [main]
jobs:
  deploy:
    runs-on: ubuntu-latest
    environment: production
    env:
      HAVCON_IAC_TOOL: {tool}
    steps:
      - run: {plan}
      - run: {apply}
"""
TOOLS = [
    ("terraform", "terraform plan -input=false -out=release.tfplan", "terraform apply -input=false release.tfplan"),
    ("opentofu", "tofu plan -input=false -out=release.tfplan", "tofu apply -input=false release.tfplan"),
    ("pulumi", "pulumi preview --save-plan release.json", "pulumi up --yes --plan release.json"),
]


@pytest.mark.parametrize(("tool", "plan", "apply"), TOOLS)
def test_tool_choice_cannot_exempt_apply(tool: str, plan: str, apply: str) -> None:
    findings = scan_diff(diff(PATH, WORKFLOW.format(tool=tool, plan=plan, apply=apply)))
    assert [(f.vector, f.line) for f in findings] == [("gitops", 12)]


@pytest.mark.parametrize(("tool", "plan", "apply"), TOOLS)
def test_saved_plan_alone_not_flagged(tool: str, plan: str, apply: str) -> None:
    assert not scan_diff(diff(PATH, WORKFLOW.format(tool=tool, plan=plan, apply="echo planned")))


def test_existing_apply_flagged_on_trigger_change(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    workflow = tmp_path / PATH
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW.format(tool="terraform", plan=TOOLS[0][1], apply=TOOLS[0][2]))
    git(tmp_path, "add", PATH)
    git(tmp_path, "-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "Fixture")
    findings = scan_diff(diff(PATH, "  pull_request:"), cwd=tmp_path)
    assert [finding.message for finding in findings] == ["IaC apply needs release policy review"]


@pytest.mark.parametrize("command", ["pulumi up --yes", "pulumi destroy", "pulumi stack rm", "tofu destroy"])
def test_unreviewed_iac_mutation(command: str) -> None:
    assert scan_diff(diff("scripts/release.sh", command))
