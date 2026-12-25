"""Namespace scope for the LLM agent's tools.

Whatever the agent can read is sent to the LLM provider, so the agent may only see
namespaces HavCon is allowed to act on: HAVCON_WATCH_NAMESPACES when set, otherwise
every namespace except the protected ones.
"""
from __future__ import annotations

from src.policy import is_protected_namespace, watched_namespaces

CLUSTER_WIDE = ("", "all", "*")


def namespace_allowed(namespace: str | None) -> bool:
    if namespace is None or namespace in CLUSTER_WIDE:
        return False
    watched = watched_namespaces()
    if watched:
        return namespace in watched
    return not is_protected_namespace(namespace)


def refusal(namespace: str | None) -> str:
    return f"[refused: namespace '{namespace or 'all'}' is outside HavCon's scope; name a watched namespace]"


def filter_namespaced(records: list[dict]) -> list[dict]:
    """Drop records from namespaces outside the scope (for cluster-wide listings)."""
    return [r for r in records if namespace_allowed(r.get("namespace"))]


def scope_tools(tools: list) -> list:
    """Wrap tools (e.g. from an MCP server) that take a `namespace` argument so out-of-scope calls are refused."""
    from langchain_core.tools import StructuredTool

    wrapped = []
    for t in tools:
        props = getattr(t.args_schema, "get", None) and t.args_schema.get("properties", {})
        if props is None:
            props = (t.args_schema.model_json_schema().get("properties", {}) if t.args_schema else {})
        if "namespace" not in props:
            wrapped.append(t)
            continue

        async def _call(_t=t, **kw):
            ns = kw.get("namespace")
            if not namespace_allowed(ns):
                return refusal(ns)
            return await _t.ainvoke(kw)

        wrapped.append(
            StructuredTool(
                name=t.name,
                description=t.description,
                args_schema=t.args_schema,
                coroutine=_call,
                response_format=getattr(t, "response_format", "content"),
            )
        )
    return wrapped
