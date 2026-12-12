import pytest

from src.config import settings
from src.providers import tools
from src.scope import namespace_allowed, scope_tools


@pytest.fixture(autouse=True)
def _scope(monkeypatch):
    monkeypatch.setattr(settings, "havcon_watch_namespaces", "staging")
    monkeypatch.setattr(settings, "havcon_protected_namespaces", "kube-system")


def test_allowed_rules(monkeypatch):
    assert namespace_allowed("staging")
    assert not namespace_allowed("payments-staging")
    assert not namespace_allowed("all") and not namespace_allowed(None)
    monkeypatch.setattr(settings, "havcon_watch_namespaces", "")
    assert namespace_allowed("payments-staging") and not namespace_allowed("kube-system")


def test_logs_for_other_namespace_refused():
    out = tools.cluster_get_pod_logs.invoke({"namespace": "payments-staging", "pod_name": "x"})
    assert out.startswith("[refused")


def test_cluster_wide_listing_is_filtered():
    for t in (tools.cluster_list_pods, tools.cluster_list_deployments):
        rows = t.invoke({"namespace": "all"})
        assert rows and {r["namespace"] for r in rows} == {"staging"}


def test_named_other_namespace_listing_refused():
    assert "error" in tools.cluster_list_namespace_events.invoke({"namespace": "payments-staging"})[0]
    assert "error" in tools.cost_namespace_allocation_spend.invoke({"namespace": "payments-staging"})


@pytest.mark.asyncio
async def test_mcp_style_tool_wrapped():
    from langchain_core.tools import StructuredTool

    calls = []

    async def real(namespace: str) -> str:
        calls.append(namespace)
        return "ok"

    t = StructuredTool.from_function(coroutine=real, name="pods_list", description="d")
    (w,) = scope_tools([t])
    assert (await w.ainvoke({"namespace": "payments-staging"})).startswith("[refused")
    assert await w.ainvoke({"namespace": "staging"}) == "ok"
    assert calls == ["staging"]
