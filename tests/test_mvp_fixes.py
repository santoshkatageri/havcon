"""Regression tests for the MVP blocking issues listed in HANDOVER.md."""
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from src.agents.supervisor import build_havcon_graph
from src.config import settings
from src.llm import OfflineDeterministicChatModel
from src.providers.tools import get_local_provider_tools
from src.providers.types import ContainerStatusRecord, PodRecord
from src.store import MemoryStore, get_store, reset_store_for_tests
from src.workflows.watcher import CrashIncident, CrashWatcher, run_watcher_once

# ------------------------------------------------------------ fixtures
OOM_MANIFEST = """\
# ledger worker
apiVersion: apps/v1
kind: Deployment
metadata:
  name: ledger-worker
  namespace: payments-staging
spec:
  template:
    spec:
      containers:
        - name: ledger-worker
          image: ledger:1.0
          resources:
            requests:
              memory: 256Mi
            limits:
              memory: 512Mi   # crash value
"""


class FakeCluster:
    """Cluster with one OOM-looping Deployment (512Mi limit)."""

    def __init__(self, containers=None, revisions=None):
        self.containers = containers or [
            {"name": "ledger-worker", "image": "ledger:1.0", "resources": {"limits": {"memory": "512Mi"}, "requests": {"memory": "256Mi"}}}
        ]
        self.revisions = revisions or []
        self.patched = []

    def get_deployment_containers(self, namespace, name):
        return self.containers

    def list_revisions(self, namespace, name):
        return self.revisions

    def list_namespace_events(self, namespace):
        return []

    def list_nodes(self):
        return []

    def get_pod_logs(self, namespace, pod_name, tail_lines=50):
        return "boom"

    argo = None

    def argo_app(self, namespace, name):
        return self.argo

    generation = 1
    complete = True
    pods = None  # list[PodRecord]; default: the one OOM-looping pod

    def list_pods(self, namespace=None):
        if self.pods is not None:
            return [p for p in self.pods if namespace in (None, "all", p.namespace)]
        return [
            PodRecord("payments-staging", "ledger-worker-abc", "ledger-worker", "Running", "", [ContainerStatusRecord("ledger-worker", 5, "OOMKilled", ready=False)])
        ]

    def rollout_status(self, namespace, name):
        return self.generation, self.complete

    def apply_container_patch(self, namespace, name, container, changes):
        self.patched.append((namespace, name, container, changes))


def _oom_incident():
    return CrashIncident(namespace="payments-staging", pod_name="ledger-worker-abc", workload="ledger-worker", reason="OOMKilled", container="ledger-worker")


class _OneIncidentWatcher(CrashWatcher):
    def __init__(self, cluster):
        super().__init__()
        self.cluster_provider = cluster

    def scan_once(self):
        return [_oom_incident()]


# ------------------------------------------- 1. watcher posts to Slack
@pytest.mark.asyncio
async def test_watcher_posts_approval_blocks_to_slack(monkeypatch):
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-test")
    monkeypatch.setattr(settings, "slack_alert_channel", "#alerts-test")
    monkeypatch.setattr(settings, "havcon_prod", 1)  # approval flow, not auto-heal
    posted = MagicMock()
    with patch("src.notify.WebClient") as web:
        web.return_value.chat_postMessage = posted
        await run_watcher_once(watcher=_OneIncidentWatcher(FakeCluster()))

    assert posted.call_count == 2  # the incident message, then the report follow-up
    kwargs = posted.call_args_list[0].kwargs
    assert kwargs["channel"] == "#alerts-test"
    ids = [e["action_id"] for b in kwargs["blocks"] if b["type"] == "actions" for e in b["elements"]]
    assert ids == ["approve_remediation", "reject_remediation"]


@pytest.mark.asyncio
async def test_watcher_without_slack_token_logs_instead_of_posting(monkeypatch, capsys):
    monkeypatch.setattr(settings, "slack_bot_token", "")
    monkeypatch.setattr(settings, "havcon_prod", 1)
    with patch("src.notify.WebClient") as web:
        await run_watcher_once(watcher=_OneIncidentWatcher(FakeCluster()))
    web.assert_not_called()
    assert "DRY-RUN Slack message" in capsys.readouterr().out


# ----------------------------------------- 2. store-backed dedupe
@pytest.mark.asyncio
async def test_dedupe_survives_a_new_watcher_process(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 1)
    cluster = FakeCluster()
    first = await run_watcher_once(watcher=_OneIncidentWatcher(cluster))
    # A CronJob run is a brand-new process: new watcher object, same store.
    second = await run_watcher_once(watcher=_OneIncidentWatcher(cluster))
    assert len(first) == 1
    assert second == []
    created = [e for e in get_store().list_audit_events() if e["action_type"] == "proposal_created"]
    assert len(created) == 1


@pytest.mark.asyncio
async def test_dedupe_ignores_a_flapping_reason_for_the_same_workload(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 1)
    cluster = FakeCluster()
    await run_watcher_once(watcher=_OneIncidentWatcher(cluster))

    class Flapped(_OneIncidentWatcher):
        def scan_once(self):
            return [CrashIncident("payments-staging", "ledger-worker-xyz", "ledger-worker", "CrashLoopBackOff", "ledger-worker")]

    assert await run_watcher_once(watcher=Flapped(cluster)) == []


@pytest.mark.asyncio
async def test_dedupe_expires_after_cooldown(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 1)
    monkeypatch.setattr(settings, "watcher_cooldown_seconds", 1)
    cluster = FakeCluster()
    await run_watcher_once(watcher=_OneIncidentWatcher(cluster))
    time.sleep(1.2)
    again = await run_watcher_once(watcher=_OneIncidentWatcher(cluster))
    assert len(again) == 1


# ------------------------- 3. real patch content + proper YAML merge
def test_oom_patch_raises_limit_above_crash_value():
    from src.remediation import build_remediation

    rem = build_remediation(_oom_incident(), FakeCluster())
    assert rem.kind == "resources"
    assert rem.changes == {"resources": {"limits": {"memory": "1Gi"}}}
    assert rem.monthly_cost_delta_usd > 0


def test_oom_at_cap_is_not_auto_patched(monkeypatch):
    from src.remediation import build_remediation

    monkeypatch.setattr(settings, "havcon_max_memory_limit_mib", 512)
    assert build_remediation(_oom_incident(), FakeCluster()).kind == "manual"


def test_yaml_merge_updates_in_place_without_duplicate_keys():
    from ruamel.yaml import YAML

    from src.remediation import merge_changes_into_manifest

    out = merge_changes_into_manifest(OOM_MANIFEST, "ledger-worker", "ledger-worker", {"resources": {"limits": {"memory": "1Gi"}}})
    assert out.count("resources:") == 1
    assert "# ledger worker" in out  # comments survive
    doc = YAML(typ="safe").load(out)
    res = doc["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert res == {"requests": {"memory": "256Mi"}, "limits": {"memory": "1Gi"}}


@pytest.mark.parametrize("indent_dash", [0, 2])
def test_yaml_merge_keeps_list_indentation_so_the_diff_is_one_line(indent_dash):
    from src.remediation import merge_changes_into_manifest

    pad = " " * indent_dash
    manifest = (
        "kind: Deployment\nmetadata:\n  name: w\nspec:\n  template:\n    spec:\n      containers:\n"
        f"      {pad}- name: c\n      {pad}  image: i\n      {pad}  resources:\n      {pad}    limits:\n      {pad}      memory: 128Mi\n"
    )
    out = merge_changes_into_manifest(manifest, "w", "c", {"resources": {"limits": {"memory": "256Mi"}}})
    changed = [l for l in out.splitlines() if l not in manifest.splitlines()]
    assert changed == [f"      {pad}      memory: 256Mi"]


def test_github_pr_commits_merged_manifest_and_checks_path_before_branching(monkeypatch):
    from src.api import github_pr

    monkeypatch.setattr(settings, "github_token", "t")
    monkeypatch.setattr(settings, "github_repo", "o/r")
    monkeypatch.setattr(settings, "havcon_dry_run", 0)
    repo = MagicMock()
    repo.get_contents.return_value = SimpleNamespace(decoded_content=OOM_MANIFEST.encode(), sha="abc")
    repo.create_pull.return_value = SimpleNamespace(html_url="https://github.com/o/r/pull/1")
    proposal = {
        "thread_id": "t1", "namespace": "payments-staging", "deployment_name": "ledger-worker", "reason": "OOMKilled",
        "remediation": {"kind": "resources", "container": "ledger-worker", "summary": "raise", "changes": {"resources": {"limits": {"memory": "1Gi"}}}},
        "estimated_monthly_savings": -3.0, "analysis": "x",
    }
    with patch("src.api.github_pr.Github") as gh:
        gh.return_value.get_repo.return_value = repo
        url = github_pr.create_gitops_remediation_pr(proposal, "slack:U1")
    assert url.endswith("/pull/1")
    committed = repo.update_file.call_args.kwargs["content"]
    assert committed.count("resources:") == 1 and "1Gi" in committed and "512Mi" not in committed

    # Unsafe path is rejected before any branch is created.
    repo.reset_mock()
    monkeypatch.setattr(settings, "github_manifest_path", "../etc/{workload}.yaml")
    with patch("src.api.github_pr.Github") as gh:
        gh.return_value.get_repo.return_value = repo
        with pytest.raises(ValueError):
            github_pr.create_gitops_remediation_pr(proposal, "slack:U1")
    repo.create_git_ref.assert_not_called()


# --------------------------------- 4. Slack bot loop and retries
def _event_body(event):
    return json.dumps({"type": "event_callback", "event": event})


@pytest.mark.parametrize(
    "event,headers",
    [
        ({"type": "message", "text": "hi", "channel": "C1", "bot_id": "B1"}, {}),
        ({"type": "message", "text": "hi", "channel": "C1", "subtype": "message_changed"}, {}),
        ({"type": "app_mention", "text": "hi", "channel": "C1"}, {"X-Slack-Retry-Num": "1"}),
    ],
)
def test_slack_events_ignore_bot_subtype_and_retries(event, headers):
    from src.api.slack_webhook import app

    with patch("src.api.slack_webhook._run_graph_for_text", new=AsyncMock(return_value="r")) as run, patch(
        "src.api.slack_webhook._send_slack_reply"
    ) as send:
        resp = TestClient(app).post("/slack/events", content=_event_body(event), headers={"Content-Type": "application/json", **headers})
    assert resp.status_code == 200
    run.assert_not_called()
    send.assert_not_called()


# -------------------------------------------- 5. strict postgres
def test_postgres_mode_fails_hard_when_database_is_down(monkeypatch):
    from src import store as store_mod

    monkeypatch.setattr(settings, "havcon_store", "postgres")
    reset_store_for_tests(None)
    with patch.object(store_mod.PostgresStore, "ping", side_effect=RuntimeError("db down")):
        with pytest.raises(store_mod.StoreUnavailable):
            get_store()
    # Not cached: once the database is back, the very next call works.
    with patch.object(store_mod.PostgresStore, "ping", return_value=None):
        assert isinstance(get_store(), store_mod.PostgresStore)


def test_auto_mode_still_falls_back_to_memory(monkeypatch):
    from src import store as store_mod

    monkeypatch.setattr(settings, "havcon_store", "auto")
    reset_store_for_tests(None)
    with patch.object(store_mod.PostgresStore, "ping", side_effect=RuntimeError("db down")):
        assert isinstance(get_store(), MemoryStore)


# -------------------------------------- 6. route from state, not call count
@pytest.mark.asyncio
async def test_reused_graph_runs_full_analysis_every_time():
    k8s_tools, cost_tools = get_local_provider_tools()
    graph = build_havcon_graph(k8s_tools=k8s_tools, opencost_tools=cost_tools, llm=OfflineDeterministicChatModel())
    counts = []
    for _ in range(3):
        result = await graph.ainvoke({"messages": [HumanMessage(content="Investigate")], "thread_id": "t", "iterations": 0})
        counts.append(len(result["messages"]))
    assert counts == [4, 4, 4]


@pytest.mark.asyncio
async def test_offline_analysis_follows_the_incident_not_hardcoded_workloads():
    k8s_tools, cost_tools = get_local_provider_tools()
    graph = build_havcon_graph(k8s_tools=k8s_tools, opencost_tools=cost_tools, llm=OfflineDeterministicChatModel())
    incident = {"namespace": "staging", "pod_name": "checkout-api-7d9f", "workload": "checkout-api", "reason": "CrashLoopBackOff"}
    result = await graph.ainvoke({"messages": [HumanMessage(content="x")], "thread_id": "t", "iterations": 0, "incident": incident})
    assert "staging/checkout-api" in result["messages"][-1].content
    assert "ledger-worker" not in result["messages"][-1].content


@pytest.mark.asyncio
async def test_offline_diagnosis_quotes_the_pod_event_for_config_errors():
    from langchain_core.tools import tool

    from src.agents.supervisor import offline_devops_analysis

    @tool
    def cluster_list_pods(namespace: str) -> list:
        """pods"""
        return []

    @tool
    def cluster_list_namespace_events(namespace: str) -> list:
        """events"""
        return [{"type": "Warning", "reason": "Failed", "message": 'configmap "flags" not found', "object_name": "app-1"}]

    @tool
    def cluster_get_pod_logs(namespace: str, pod_name: str, tail_lines: int = 30) -> str:
        """logs"""
        return ""

    @tool
    def cluster_list_deployments(namespace: str) -> list:
        """deployments"""
        return []

    tools = [cluster_list_pods, cluster_list_namespace_events, cluster_get_pod_logs, cluster_list_deployments]
    incident = {"namespace": "chaos", "pod_name": "app-1", "workload": "app", "reason": "CreateContainerConfigError"}
    assert 'configmap "flags" not found' in await offline_devops_analysis(tools, incident)
