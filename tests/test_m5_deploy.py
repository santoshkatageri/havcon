"""Structural checks for the in-cluster deployment manifests.

These do not need a cluster: they parse the YAML and assert the invariants that a wrong
manifest would break at apply time or at runtime.
"""

from pathlib import Path

import yaml

MANIFESTS = Path("manifests/base")
NAMESPACE = "kubenivarak"
SERVICE_ACCOUNT = "kubenivarak-agent"
CONFIG_MAP = "kubenivarak-config"
SECRET = "kubenivarak-secrets"


def _docs(name: str) -> list[dict]:
    return [d for d in yaml.safe_load_all((MANIFESTS / name).read_text()) if d]


def _by_kind(name: str, kind: str) -> dict:
    return next(d for d in _docs(name) if d["kind"] == kind)


def _pod_spec(workload: dict) -> dict:
    return workload["spec"]["template"]["spec"]


def _container(workload: dict, name: str) -> dict:
    return next(c for c in _pod_spec(workload)["containers"] if c["name"] == name)


def _env_names(container: dict) -> set[str]:
    return {e["name"] for e in container.get("env", [])}


def test_gateway_deployment_is_wired_for_slack_callbacks():
    dep = _by_kind("gateway.yaml", "Deployment")
    assert dep["metadata"]["namespace"] == NAMESPACE
    assert dep["spec"]["replicas"] == 1, "in-process double-click guard requires a single replica"

    spec = _pod_spec(dep)
    assert spec["serviceAccountName"] == SERVICE_ACCOUNT

    container = _container(dep, "gateway")
    ports = {p["name"]: p["containerPort"] for p in container["ports"]}
    assert ports["http"] == 8000

    # Both probes must hit the health endpoint the app actually serves.
    assert container["readinessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["readinessProbe"]["httpGet"]["port"] == "http"

    assert container["command"] == ["uvicorn"]
    assert "src.api.slack_webhook:app" in container["args"]


def test_gateway_selector_matches_pod_labels():
    dep = _by_kind("gateway.yaml", "Deployment")
    selector = dep["spec"]["selector"]["matchLabels"]
    labels = dep["spec"]["template"]["metadata"]["labels"]
    assert selector.items() <= labels.items(), "selector must be a subset of the pod template labels"


def test_gateway_service_targets_the_container_port_name():
    svc = _by_kind("gateway.yaml", "Service")
    dep = _by_kind("gateway.yaml", "Deployment")
    assert svc["metadata"]["namespace"] == NAMESPACE
    assert svc["spec"]["selector"].items() <= dep["spec"]["template"]["metadata"]["labels"].items()
    assert svc["spec"]["ports"][0]["targetPort"] == "http"


def test_gateway_ingress_routes_slack_paths():
    ing = _by_kind("gateway.yaml", "Ingress")
    paths = {p["path"] for rule in ing["spec"]["rules"] for p in rule["http"]["paths"]}
    assert "/slack" in paths
    assert "/healthz" in paths
    assert ing["spec"]["tls"], "Slack requires HTTPS, so TLS must be configured"


def test_watcher_cronjob_runs_the_once_mode():
    cron = _by_kind("watcher-cronjob.yaml", "CronJob")
    assert cron["metadata"]["namespace"] == NAMESPACE
    assert cron["spec"]["schedule"] == "*/5 * * * *"
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"

    job_spec = cron["spec"]["jobTemplate"]["spec"]
    pod = job_spec["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["serviceAccountName"] == SERVICE_ACCOUNT

    container = _container({"spec": {"template": {"spec": pod}}}, "watcher")
    assert container["command"] == ["python", "-m", "src.workflows.watcher"]
    assert container["args"] == ["--once"], "continuous mode is not implemented; the job must use --once"


def test_config_map_is_production_safe():
    cm = _by_kind("config.yaml", "ConfigMap")
    data = cm["data"]
    assert cm["metadata"]["namespace"] == NAMESPACE
    assert data["KUBENIVARAK_ALLOW_UNSIGNED"] == "0", "unsigned Slack requests must be refused in-cluster"
    assert data["KUBENIVARAK_STORE"] == "postgres"
    assert data["KUBENIVARAK_CLUSTER"] == "kubernetes"
    assert data["KUBENIVARAK_COST"] == "opencost"


def test_secret_template_carries_no_values():
    secret = _by_kind("secret.example.yaml", "Secret")
    assert secret["metadata"]["namespace"] == NAMESPACE
    for key, value in secret["stringData"].items():
        assert value == "", f"{key} must stay empty in the committed template"


def test_workloads_reference_the_shared_config_and_secret():
    for filename, kind in (("gateway.yaml", "Deployment"), ("watcher-cronjob.yaml", "CronJob")):
        workload = _by_kind(filename, kind)
        pod = _pod_spec(workload) if kind == "Deployment" else workload["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        sources = pod["containers"][0]["envFrom"]
        assert {"configMapRef": {"name": CONFIG_MAP}} in sources

        refs = {
            e["valueFrom"]["secretKeyRef"]["name"]
            for e in pod["containers"][0]["env"]
            if "secretKeyRef" in e.get("valueFrom", {})
        }
        assert refs == {SECRET}, f"{filename} must read credentials from {SECRET}"


def test_manifests_contain_no_literal_credentials():
    forbidden = ("xoxb-", "xoxp-", "ghp_", "github_pat_", "sk-", "BEGIN PRIVATE KEY")
    for path in sorted(MANIFESTS.glob("*.yaml")):
        text = path.read_text()
        for token in forbidden:
            assert token not in text, f"{path.name} contains a literal credential marker: {token}"

    # A password embedded in a DSN would be a hardcoded secret.
    for path in sorted(MANIFESTS.glob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text()):
            if not doc:
                continue
            for key, value in (doc.get("data") or {}).items():
                if "://" in str(value):
                    assert "@" not in str(value), f"{path.name}:{key} embeds credentials in a URL"
