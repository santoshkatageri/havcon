import pytest

from factory.rtie import scan_diff


def diff(path: str, body: str) -> str:
    lines = body.splitlines()
    return (f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
            + "".join(f"+{line}\n" for line in lines))


@pytest.mark.parametrize("command", [
    "gcloud run services replace service.yaml", "gcloud --quiet services enable run.googleapis.com",
    "gcloud projects add-iam-policy-binding project", "gcloud run deploy app",
    "aws s3api create-bucket", "az group delete", "terraform destroy",
    "terraform apply -input=false release.tfplan",
])
def test_mutations_blocked(command: str) -> None:
    assert scan_diff(diff("scripts/release.sh", command))


@pytest.mark.parametrize("command", [
    "gcloud run services describe app", "aws s3api list-buckets", "az group show",
    "terraform plan -out=release.tfplan",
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
    ("push:", "pull_request:"), ("[main]", "[dev]"), ("production", "preview"),
    ("- run: terraform apply", "- run: touch release.tfplan\n      - run: terraform apply"),
    ("- run: terraform apply", "- if: always()\n        run: terraform apply"),
    ("-out=release", "-out=other"), ("-input=false release", "-auto-approve release"),
    ("release.tfplan\n      - run: terraform apply", "release.tfplan\n      - run: terraform destroy\n      - run: terraform apply"),
])
def test_unsafe_deploy_blocked(old: str, new: str) -> None:
    assert scan_diff(diff(PATH, WORKFLOW.replace(old, new)))


def test_apply_outside_deployment_blocked() -> None:
    assert scan_diff(diff(".github/workflows/test.yml", WORKFLOW))
