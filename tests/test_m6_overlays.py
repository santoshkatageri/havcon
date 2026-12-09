"""Checks for the Kustomize base and the four environment overlays.

The overlays are rendered with the real `kustomize` binary when it is available, so these
assert on the actual output rather than on the overlay source. When the binary is missing the
structural assertions still run, so the suite stays green on a machine without it.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

MANIFESTS = Path("manifests")
BASE = MANIFESTS / "base"
OVERLAYS = MANIFESTS / "overlays"

ENVIRONMENTS = ["prod-aws", "staging-aws", "prod-gcp", "dev-kubekloud"]

KUSTOMIZE = shutil.which("kustomize") or "/home/ubuntu/.tmp/kustomize"


def _render(env: str) -> list[dict]:
    result = subprocess.run(
        [KUSTOMIZE, "build", str(OVERLAYS / env)],
        capture_output=True,
        text=True,
        check=True,
    )
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _needs_kustomize():
    return pytest.mark.skipif(
        not Path(KUSTOMIZE).exists(), reason="kustomize binary not available"
    )


def test_base_kustomization_lists_every_manifest():
    kust = yaml.safe_load((BASE / "kustomization.yaml").read_text())
    listed = set(kust["resources"])
    # secret.example.yaml is a template, never a resource: it must not be applied.
    on_disk = {p.name for p in BASE.glob("*.yaml")} - {"kustomization.yaml", "secret.example.yaml"}
    assert listed == on_disk, f"base kustomization out of sync: {listed ^ on_disk}"
    assert "secret.example.yaml" not in listed


def test_every_environment_has_an_overlay():
    found = {p.name for p in OVERLAYS.iterdir() if p.is_dir()}
    assert found == set(ENVIRONMENTS), f"unexpected overlays: {found ^ set(ENVIRONMENTS)}"


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_overlay_points_at_the_base(env: str):
    kust = yaml.safe_load((OVERLAYS / env / "kustomization.yaml").read_text())
    assert kust["resources"] == ["../../base"]


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_overlay_pins_an_image_tag(env: str):
    kust = yaml.safe_load((OVERLAYS / env / "kustomization.yaml").read_text())
    images = kust["images"]
    assert len(images) == 1
    assert images[0]["name"] == "ghcr.io/santoshkatageri/kubenivarak"
    assert images[0]["newTag"], "every overlay must pin a tag; :latest is not allowed"


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_overlay_configmap_merge_targets_the_base_namespace(env: str):
    kust = yaml.safe_load((OVERLAYS / env / "kustomization.yaml").read_text())
    generator = kust["configMapGenerator"][0]
    assert generator["name"] == "kubenivarak-config"
    assert generator["behavior"] == "merge"
    # Without this the merge cannot find the base ConfigMap and the build fails.
    assert generator["namespace"] == "kubenivarak"


@_needs_kustomize()
@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_overlay_renders_with_the_expected_shape(env: str):
    docs = _render(env)
    kinds = [d["kind"] for d in docs]
    for required in ("Deployment", "Service", "Ingress", "CronJob", "ConfigMap", "ClusterRole"):
        assert required in kinds, f"{env} is missing {required}"

    # Every namespaced object must land in the shared namespace.
    for doc in docs:
        if doc["kind"] in {"Namespace", "ClusterRole", "ClusterRoleBinding"}:
            continue
        assert doc["metadata"]["namespace"] == "kubenivarak", f"{env}: {doc['kind']} namespace drifted"


@_needs_kustomize()
@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_overlay_applies_its_own_config_values(env: str):
    docs = _render(env)
    config = next(d for d in docs if d["kind"] == "ConfigMap")
    data = config["data"]

    assert data["GITHUB_REPO"] == "santoshkatageri/ship-boring-ops"
    assert data["SLACK_ALERT_CHANNEL"].startswith("#kn-")
    # Inherited from base, not overridden: the safety switch must survive every overlay.
    assert data["KUBENIVARAK_ALLOW_UNSIGNED"] == "0"


@_needs_kustomize()
@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_overlay_rewrites_the_ingress_host(env: str):
    docs = _render(env)
    ingress = next(d for d in docs if d["kind"] == "Ingress")
    host = ingress["spec"]["rules"][0]["host"]
    assert host != "kubenivarak.example.com", f"{env} still uses the placeholder host"
    assert ingress["spec"]["tls"][0]["hosts"][0] == host
    assert ingress["spec"]["tls"][0]["secretName"] != "kubenivarak-gateway-tls"


@_needs_kustomize()
def test_environments_share_one_gitops_repo_but_use_distinct_folders():
    repos = set()
    env_dirs = set()
    for env in ENVIRONMENTS:
        docs = _render(env)
        config = next(d for d in docs if d["kind"] == "ConfigMap")
        repos.add(config["data"]["GITHUB_REPO"])
        env_dirs.add(config["data"]["GITHUB_ENV_DIR"])

    assert repos == {"santoshkatageri/ship-boring-ops"}
    assert len(env_dirs) == len(ENVIRONMENTS), f"environment folders are not unique: {env_dirs}"
    assert all(d.startswith("envs/") for d in env_dirs)
