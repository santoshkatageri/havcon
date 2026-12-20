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
    steps:
      - run: |
          terraform validate
          terraform plan -input=false -out=release.tfplan
      - run: terraform apply -input=false release.tfplan
"""


def test_deploy_allowed() -> None:
    assert not scan_diff(diff(PATH, WORKFLOW))


@pytest.mark.parametrize(("old", "new"), [
    ("branches: [main]", "branches: [main]\n    tags: ['*']"),
    ("- run: |", "- continue-on-error: true\n        run: |"),
    ("- run: terraform apply", "- working-directory: other\n        run: terraform apply"),
    ("push:", "pull_request:"), ("[main]", "[dev]"), ("production", "preview"),
    ("- run: terraform apply", "- run: touch release.tfplan\n      - run: terraform apply"),
    ("- run: terraform apply", "- if: always()\n        run: terraform apply"),
    ("-out=release", "-out=other"), ("-input=false release", "-auto-approve release"),
    ("release.tfplan\n      - run: terraform apply", "release.tfplan\n      - run: terraform destroy\n      - run: terraform apply"),
])
def test_unsafe_deploy_blocked(old: str, new: str) -> None:
    assert scan_diff(diff(PATH, WORKFLOW.replace(old, new)))[-1].message == "imperative terraform apply"


def test_apply_outside_deployment_blocked() -> None:
    assert scan_diff(diff(".github/workflows/test.yml", WORKFLOW))[0].vector == "gitops"


def test_changed_trigger_rechecks_existing_apply(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    workflow = tmp_path / PATH
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW.replace("push:", "pull_request:"))
    git(tmp_path, "add", PATH)
    git(tmp_path, "-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "Fixture")
    findings = scan_diff(diff(PATH, "  pull_request:"), cwd=tmp_path)
    assert [finding.message for finding in findings] == ["unprotected IaC deployment"]


@pytest.mark.parametrize("step", [
    "run: tofu apply -auto-approve",
    'run: "$TF_BIN" apply release.tfplan',
    "run: docker run hashicorp/terraform:1.9 apply release.tfplan",
    "tf_actions_subcommand: apply",
])
def test_alternate_apply_forms_blocked(step: str) -> None:
    assert scan_diff(diff(".github/workflows/ci.yml", step))[0].vector == "gitops"


@pytest.mark.parametrize(("tool", "plan", "apply"), [
    ("opentofu", "tofu plan -input=false -out=release.tfplan", "tofu apply -input=false release.tfplan"),
    ("pulumi", "pulumi preview --save-plan release.json", "pulumi up --yes --plan release.json"),
])
def test_explicit_iac_choice(tool, plan, apply):
    workflow = WORKFLOW.replace("terraform validate", "echo release").replace(
        "terraform plan -input=false -out=release.tfplan", plan
    ).replace("terraform apply -input=false release.tfplan", apply)
    assert scan_diff(diff(PATH, workflow))
    selected = workflow.replace("    steps:", f"    env:\n      HAVCON_IAC_TOOL: {tool}\n    steps:")
    assert not scan_diff(diff(PATH, selected))
    for invalid in (
        selected.replace(f"HAVCON_IAC_TOOL: {tool}", "HAVCON_IAC_TOOL: unknown"),
        selected.replace(apply, apply.replace("release.", "different.")),
        selected.replace("environment: production", "environment: dev"),
        selected.replace(apply, "terraform apply -input=false release.tfplan"),
    ):
        assert scan_diff(diff(PATH, invalid))


@pytest.mark.parametrize("command", ["pulumi up --yes", "pulumi destroy", "pulumi stack rm", "tofu destroy"])
def test_unreviewed_iac_mutation(command):
    assert scan_diff(diff("scripts/release.sh", command))
