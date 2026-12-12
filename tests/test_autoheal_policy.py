"""Approval policy, auto-heal paths (direct patch vs GitOps push) and failure planning."""
import subprocess
import time
from types import SimpleNamespace

import pytest
from langchain_core.tools import tool

from src import policy
from src.agents.supervisor import _find_tool
from src.autoheal import try_auto_heal
from src.config import settings
from src.diagnosis import canonical_reason, pick_reason
from src.providers.real import _container_status, _workload_name
from src.remediation import build_remediation
from src.store import get_store
from tests.test_mvp_fixes import OOM_MANIFEST, FakeCluster, _oom_incident

RESOURCES = {"resources": {"limits": {"memory": "1Gi"}}}


def _proposal(store=None, ns="chaos", changes=RESOURCES, kind="resources"):
    proposal = {
        "thread_id": "t1", "namespace": ns, "deployment_name": "ledger-worker", "reason": "OOMKilled",
        "remediation": {"kind": kind, "container": "ledger-worker", "summary": "raise memory", "changes": changes},
    }
    return proposal, get_store().enqueue_remediation_proposal(proposal)


# ----------------------------------------------------------------- policy
def test_prod_flag_is_the_only_thing_that_requires_approval(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 0)
    assert not policy.requires_approval()
    monkeypatch.setattr(settings, "havcon_prod", 1)
    assert policy.requires_approval()


def test_announce_mode_audits_auto_approve_loudly(monkeypatch, caplog):
    monkeypatch.setattr(settings, "havcon_prod", 0)
    policy.announce_mode(get_store())
    assert "AUTO-APPROVE" in caplog.text
    assert [e["action_type"] for e in get_store().list_audit_events()] == ["approval_mode"]


# --------------------------------------------------------------- auto-heal
def test_auto_heal_patches_non_argo_workload_and_audits(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 0)
    cluster = FakeCluster()
    proposal, msg_id = _proposal()
    applied, note, *_ = try_auto_heal(proposal, msg_id, cluster)
    assert applied and "direct API patch" in note
    assert cluster.patched == [("chaos", "ledger-worker", "ledger-worker", RESOURCES)]
    assert "auto_applied" in [e["action_type"] for e in get_store().list_audit_events()]
    assert get_store().claim_proposal(msg_id) is None  # archived


def test_auto_heal_refused_in_prod_and_in_protected_namespaces(monkeypatch):
    cluster = FakeCluster()
    monkeypatch.setattr(settings, "havcon_prod", 1)
    proposal, msg_id = _proposal()
    assert try_auto_heal(proposal, msg_id, cluster)[0] is False
    monkeypatch.setattr(settings, "havcon_prod", 0)
    proposal, msg_id = _proposal(ns="argocd")
    assert try_auto_heal(proposal, msg_id, cluster)[0] is False
    assert cluster.patched == []


def test_auto_heal_is_rate_limited_per_workload(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 0)
    cluster = FakeCluster()
    first = try_auto_heal(*_proposal(), cluster)
    second = try_auto_heal(*_proposal(), cluster)
    assert first[0] is True and second[0] is False
    assert "rate limit" in second[1]
    assert len(cluster.patched) == 1


def test_argo_managed_workload_is_not_patched_directly(monkeypatch):
    monkeypatch.setattr(settings, "havcon_prod", 0)
    monkeypatch.setattr(settings, "havcon_gitops_push", 0)
    cluster = FakeCluster()
    cluster.argo = "my-app"
    applied, note, *_ = try_auto_heal(*_proposal(), cluster)
    assert not applied and "Argo CD app 'my-app'" in note
    assert cluster.patched == []


def test_argo_managed_workload_is_fixed_through_git(monkeypatch, tmp_path):
    def git(*args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    bare, work = tmp_path / "remote.git", tmp_path / "work"
    git("init", "--bare", "-b", "main", str(bare))
    git("clone", str(bare), str(work))
    (work / "ledger-worker").mkdir()
    (work / "ledger-worker/deployment.yaml").write_text(OOM_MANIFEST)
    git("add", ".", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init", cwd=work)
    git("push", "origin", "HEAD:main", cwd=work)

    monkeypatch.setattr(settings, "havcon_prod", 0)
    monkeypatch.setattr(settings, "havcon_gitops_push", 1)
    monkeypatch.setattr(settings, "havcon_gitops_local_dir", str(work))
    cluster = FakeCluster()
    cluster.argo = "my-app"
    applied, note, *_ = try_auto_heal(*_proposal(), cluster)

    assert applied and "git commit" in note
    assert cluster.patched == []  # no direct patch that Argo would revert
    pushed = subprocess.run(["git", "--git-dir", str(bare), "show", "main:ledger-worker/deployment.yaml"], capture_output=True, text=True, check=True).stdout
    assert "memory: 1Gi" in pushed and pushed.count("resources:") == 1


# ----------------------------------------------------------------- planning
def test_crashloop_after_bad_rollout_rolls_back_to_previous_revision():
    good = {"name": "app", "image": "app:1.0", "command": ["serve"]}
    bad = {"name": "app", "image": "app:1.0", "command": ["serve", "--bogus"], "env": [{"name": "X", "value": "1"}]}
    cluster = FakeCluster(containers=[bad], revisions=[{"revision": 2, "created": time.time() - 60, "containers": [bad]}, {"revision": 1, "created": time.time() - 9999, "containers": [good]}])
    incident = _oom_incident().__class__(namespace="chaos", pod_name="p", workload="app", reason="CrashLoopBackOff", container="app")
    rem = build_remediation(incident, cluster)
    assert rem.kind == "rollback"
    assert rem.changes == {"command": ["serve"], "env": None}


def _crashloop():
    return _oom_incident().__class__(namespace="chaos", pod_name="p", workload="app", reason="CrashLoopBackOff", container="app")


def test_rollback_only_targets_the_immediately_previous_revision():
    bad = {"name": "app", "image": "app:3"}
    same = {"name": "app", "image": "app:3"}
    older_good = {"name": "app", "image": "app:1"}
    revs = [
        {"revision": 3, "created": time.time() - 60, "containers": [bad]},
        {"revision": 2, "created": time.time() - 999, "containers": [same]},  # identical spec: nothing to roll back to
        {"revision": 1, "created": time.time() - 9999, "containers": [older_good]},  # never skipped ahead to
    ]
    assert build_remediation(_crashloop(), FakeCluster(containers=[bad], revisions=revs)).kind == "manual"


def test_crashloop_in_an_old_revision_is_not_rolled_back():
    good = {"name": "app", "image": "app:1"}
    bad = {"name": "app", "image": "app:2"}
    revs = [{"revision": 2, "created": time.time() - 86400, "containers": [bad]}, {"revision": 1, "created": time.time() - 90000, "containers": [good]}]
    rem = build_remediation(_crashloop(), FakeCluster(containers=[bad], revisions=revs))
    assert rem.kind == "manual" and "not rolled out" in rem.summary


def test_direct_patch_is_guarded_by_resource_version(monkeypatch):
    from unittest.mock import MagicMock

    from src.providers.real import KubernetesClusterProvider

    p = KubernetesClusterProvider.__new__(KubernetesClusterProvider)
    p.apps = MagicMock()
    dep = MagicMock()
    dep.metadata.resource_version = "42"
    dep.spec.template.spec.containers = []
    p.apps.read_namespaced_deployment.return_value = dep
    import src.providers.real as real

    monkeypatch.setattr(real, "_containers_as_dicts", lambda c: [{"name": "app", "image": "a"}])
    p.apply_container_patch("ns", "app", "app", {"image": "b"})
    ops = p.apps.patch_namespaced_deployment.call_args.kwargs["body"]
    assert ops[0] == {"op": "test", "path": "/metadata/resourceVersion", "value": "42"}
    assert ops[1]["op"] == "replace"


def test_crashloop_without_history_needs_a_human():
    incident = _oom_incident().__class__(namespace="chaos", pod_name="p", workload="app", reason="CrashLoopBackOff", container="app")
    assert build_remediation(incident, FakeCluster()).kind == "manual"


def test_unschedulable_lowers_oversized_request():
    from src.providers.types import NamespaceEventRecord, NodeRecord

    cluster = FakeCluster(containers=[{"name": "app", "resources": {"requests": {"memory": "64Gi"}}}])
    cluster.list_nodes = lambda: [NodeRecord("n", 4000, 8192, 0.0)]
    cluster.list_namespace_events = lambda ns: [NamespaceEventRecord(ns, "Warning", "FailedScheduling", "0/2 nodes: Insufficient memory", "p")]
    incident = _oom_incident().__class__(namespace="chaos", pod_name="p", workload="app", reason="Unschedulable", container="app")
    rem = build_remediation(incident, cluster)
    assert rem.changes == {"resources": {"requests": {"memory": "2Gi"}}}


def test_reason_priority_and_canonicalisation():
    assert pick_reason("CrashLoopBackOff", ["OOMKilled"]) == "OOMKilled"
    assert pick_reason("", [], ready_failing=True) == "ReadinessProbeFailing"
    assert canonical_reason("ErrImagePull") == "ImagePullBackOff"


# -------------------------------------------- real provider helpers
def _cs(waiting=None, terminated=None, last_terminated=None, running=False, ready=True):
    ref = lambda r: SimpleNamespace(reason=r, message="m") if r else None
    return SimpleNamespace(
        name="c", restart_count=3, ready=ready,
        state=SimpleNamespace(waiting=ref(waiting), terminated=ref(terminated), running=object() if running else None),
        last_state=SimpleNamespace(terminated=ref(last_terminated)),
    )


def test_crashloop_caused_by_oom_is_reported_as_oom():
    assert _container_status(_cs(waiting="CrashLoopBackOff", last_terminated="OOMKilled")).reason == "OOMKilled"


def test_error_exit_between_restarts_counts_as_crashloop():
    assert _container_status(_cs(terminated="Error")).reason == "CrashLoopBackOff"  # restart_count=3 in _cs


def test_error_exit_after_an_oom_kill_is_still_reported_as_oom():
    assert _container_status(_cs(terminated="Error", last_terminated="OOMKilled")).reason == "OOMKilled"


def test_recovered_pod_with_old_oom_is_not_flagged():
    assert _container_status(_cs(running=True, last_terminated="OOMKilled")).reason == "Running"


def test_workload_name_comes_from_owner_not_pod_name():
    meta = SimpleNamespace(name="web-7d9f-abcde", labels={}, owner_references=[SimpleNamespace(kind="ReplicaSet", name="web-7d9f")])
    assert _workload_name(SimpleNamespace(metadata=meta)) == "web"


# ------------------------------------------------- MCP tool naming
def test_find_tool_falls_back_to_unprefixed_mcp_names():
    @tool
    def list_pods(namespace: str) -> str:
        """pods"""
        return "x"

    assert _find_tool([list_pods], "cluster_list_pods") is list_pods
    assert _find_tool([list_pods], "cluster_get_pod_logs") is None


def test_mcp_transport_follows_the_url():
    from src.mcp_client import _transport_for

    assert _transport_for("http://k8s:8080/sse") == "sse"
    assert _transport_for("http://opencost:9003/mcp") == "streamable_http"


def test_only_listed_approvers_can_act_on_a_proposal(monkeypatch):
    from src.api.slack_webhook import process_slack_action_payload

    monkeypatch.setattr(settings, "slack_approver_ids", "UGOOD")
    msg_id = get_store().enqueue_remediation_proposal({"thread_id": "t"})
    payload = {"user": {"id": "UEVIL"}, "actions": [{"action_id": "reject_remediation", "value": str(msg_id)}]}
    assert "not allowed" in process_slack_action_payload(payload)["text"]
    assert get_store().claim_proposal(msg_id) is not None  # untouched


def test_failed_pr_keeps_the_proposal_pending_for_retry():
    from src.api.slack_webhook import process_slack_action_payload

    msg_id = get_store().enqueue_remediation_proposal({"thread_id": "t"})
    payload = {"user": {"id": "U1"}, "actions": [{"action_id": "approve_remediation", "value": str(msg_id)}]}

    def failing_pr(proposal, approved_by):
        raise RuntimeError("github down")

    assert "Could not open the PR" in process_slack_action_payload(payload, pr_creator=failing_pr)["text"]
    assert "created: https://pr/1" in process_slack_action_payload(payload, pr_creator=lambda proposal, approved_by: "https://pr/1")["text"]


def test_missing_action_value_is_a_400_not_a_crash():
    from fastapi import HTTPException

    from src.api.slack_webhook import process_slack_action_payload

    with pytest.raises(HTTPException) as err:
        process_slack_action_payload({"user": {"id": "U"}, "actions": [{"action_id": "approve_remediation"}]})
    assert err.value.status_code == 400
