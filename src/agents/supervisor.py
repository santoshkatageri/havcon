from __future__ import annotations

from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from src.agents.devops_agent import create_devops_specialist
from src.agents.finops_agent import create_finops_specialist
from src.config import settings
from src.diagnosis import classify_logs, pick_reason
from src.llm import get_chat_model
from src.state import AgentState


class RouteDecision(BaseModel):
    next_worker: Literal["devops_agent", "finops_agent", "FINISH"] = Field(
        description="Choose devops_agent for K8s health/logs, finops_agent for costs/waste, or FINISH when done."
    )
    reasoning: str = Field(description="Brief explanation for routing choice.")


SUPERVISOR_PROMPT = (
    "You are Havcon Supervisor coordinating a DevOps SRE and a FinOps Architect. "
    "1. Route cluster diagnostics, pod crashes, and YAML patches to 'devops_agent'. "
    "2. Route namespace spend, idle resource calculations, and node pricing to 'finops_agent'. "
    "3. Once both health and cost perspectives have been gathered (or max steps reached), choose 'FINISH'."
)


def _find_tool(tools: list, name: str):
    """Exact name first; otherwise match on the part after the ``cluster_``/``cost_``
    prefix so MCP servers that name tools differently (``list_pods``) still resolve."""
    for tool in tools:
        if getattr(tool, "name", "") == name:
            return tool
    bare = name.split("_", 1)[1] if "_" in name else name
    for tool in tools:
        tool_name = getattr(tool, "name", "")
        if tool_name == bare or tool_name.endswith(f"_{bare}"):
            return tool
    return None


async def _invoke_tool_safe(tools: list, name: str, args: dict):
    tool = _find_tool(tools, name)
    if not tool:
        return {"error": f"tool {name} not available"}
    try:
        # ainvoke works for both sync (local) and async-only (MCP) tools.
        return await tool.ainvoke(args)
    except Exception as exc:  # a failing tool must not abort the whole triage
        return {"error": f"tool {name} failed: {exc}"}


def _as_list(value) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _num(data, key: str) -> float:
    try:
        return float(data.get(key, 0.0)) if isinstance(data, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


async def offline_devops_analysis(k8s_tools: list, incident: dict | None) -> str:
    """Deterministic diagnosis built from tool output for the incident's own
    namespace/pod. Without an incident it scans for the first unhealthy pod."""
    pods = _as_list(await _invoke_tool_safe(k8s_tools, "cluster_list_pods", {"namespace": (incident or {}).get("namespace", "all")}))
    if not incident:
        for pod in pods:
            reason = pick_reason(pod.get("reason", ""), [c.get("reason", "") for c in pod.get("container_statuses", [])])
            if reason:
                incident = {"namespace": pod["namespace"], "pod_name": pod["pod_name"], "workload": pod["workload"], "reason": reason}
                break
    if not incident:
        return "[DevOps Analysis]\nRoot cause: no crashing workload found.\nSuggested action: no action required."

    ns, pod_name, workload, reason = incident["namespace"], incident["pod_name"], incident["workload"], incident["reason"]
    events = _as_list(await _invoke_tool_safe(k8s_tools, "cluster_list_namespace_events", {"namespace": ns}))
    related = [e for e in events if e.get("object_name") in ("", pod_name) or str(e.get("object_name", "")).startswith(workload)]
    warnings = [f"{e.get('reason')}: {e.get('message')}" for e in related if e.get("type") == "Warning"][-5:]
    logs = await _invoke_tool_safe(k8s_tools, "cluster_get_pod_logs", {"namespace": ns, "pod_name": pod_name, "tail_lines": 30})
    logs = logs if isinstance(logs, str) else str(logs)
    deployments = _as_list(await _invoke_tool_safe(k8s_tools, "cluster_list_deployments", {"namespace": ns}))
    dep = next((d for d in deployments if d.get("name") == workload), {})

    if reason == "OOMKilled":
        limit = dep.get("memory_limit_mib")
        cause = f"container was OOMKilled at its {limit}Mi memory limit" if limit else "container was OOMKilled"
        action = "raise the memory limit"
    elif reason in {"ImagePullBackOff", "ErrImagePull"}:
        cause = "the image cannot be pulled (wrong tag, missing image or registry access)"
        action = "roll back to the last working image or fix the image reference"
    elif reason == "CrashLoopBackOff":
        cause = "container keeps crashing on startup: " + classify_logs(logs)[1]
        action = "roll back to the last working revision or fix the configuration"
    elif reason == "Unschedulable":
        cause = "pod cannot be scheduled: " + (next((w for w in warnings if "FailedScheduling" in w), "no node satisfies its requests"))
        action = "lower the resource requests so the pod fits a node"
    elif reason == "CreateContainerConfigError":
        cause = "the container cannot be created: " + (warnings[-1] if warnings else "a referenced ConfigMap/Secret or key is missing")
        action = "roll back to the last working revision or create the missing ConfigMap/Secret"
    elif reason == "ReadinessProbeFailing":
        cause = "the container runs but fails its readiness probe: " + (warnings[-1] if warnings else "no probe event recorded")
        action = "investigate manually: no safe automatic change is known"
    else:
        cause = reason
        action = "investigate manually"

    return (
        "[DevOps Analysis]\n"
        f"Root cause: {ns}/{workload} (pod {pod_name}) {reason}: {cause}.\n"
        f"Suggested action: {action}.\n"
        f"Events: {warnings or 'none'}\n"
        f"Log tail: {logs.strip()[-600:] or '(empty)'}"
    )


async def offline_finops_analysis(opencost_tools: list, incident: dict | None) -> str:
    if incident:
        wl = await _invoke_tool_safe(
            opencost_tools,
            "cost_workload_monthly_cost",
            {"namespace": incident["namespace"], "workload": incident["workload"]},
        )
        subject = f"{incident['namespace']}/{incident['workload']}"
    else:
        wl = await _invoke_tool_safe(opencost_tools, "cost_idle_waste", {"namespace": "all"})
        subject = "cluster idle waste"
    idle = await _invoke_tool_safe(opencost_tools, "cost_idle_waste", {"namespace": (incident or {}).get("namespace", "all")})
    hourly = _num(wl, "hourly_cost_usd") or _num(wl, "idle_hourly_waste_usd")
    monthly = _num(wl, "monthly_cost_usd") or _num(wl, "idle_monthly_waste_usd")
    return (
        "[FinOps Analysis]\n"
        + ("(pricing is simulated: HAVCON_COST=simulated)\n" if settings.havcon_cost.strip().lower() != "opencost" else "")
        + f"Cost impact: {subject} hourly ${hourly:.4f}/hr (monthly ${monthly:.2f}/mo); "
        f"namespace idle waste ${_num(idle, 'idle_hourly_waste_usd'):.4f}/hr (${_num(idle, 'idle_monthly_waste_usd'):.2f}/mo)."
    )


def build_havcon_graph(
    k8s_tools: list,
    opencost_tools: list,
    llm: BaseChatModel | None = None,
    max_iterations: int = 4,
):
    model = llm or get_chat_model()
    offline_mode = bool(getattr(model, "offline_mode", False))

    if not offline_mode:
        devops_agent = create_devops_specialist(model, k8s_tools)
        finops_agent = create_finops_specialist(model, opencost_tools)
    else:
        devops_agent = None
        finops_agent = None

    router_llm = model.with_structured_output(RouteDecision)

    def supervisor_node(state: AgentState):
        iterations = state.get("iterations", 0)
        if iterations >= max_iterations:
            return {"next_worker": "FINISH", "iterations": iterations}

        decision = router_llm.invoke([SystemMessage(content=SUPERVISOR_PROMPT)] + state["messages"])
        return {
            "next_worker": decision.next_worker,
            "iterations": iterations + 1,
        }

    async def run_devops(state: AgentState):
        if offline_mode:
            return {"messages": [AIMessage(content=await offline_devops_analysis(k8s_tools, state.get("incident")))]}

        result = await devops_agent.ainvoke({"messages": state["messages"]})
        last_msg = result["messages"][-1]
        return {"messages": [AIMessage(content=f"[DevOps Analysis]\n{last_msg.content}")]}

    async def run_finops(state: AgentState):
        if offline_mode:
            return {"messages": [AIMessage(content=await offline_finops_analysis(opencost_tools, state.get("incident")))]}

        result = await finops_agent.ainvoke({"messages": state["messages"]})
        last_msg = result["messages"][-1]
        return {"messages": [AIMessage(content=f"[FinOps Analysis]\n{last_msg.content}")]}

    def synthesize_node(state: AgentState):
        summary_prompt = SystemMessage(
            content=(
                "Synthesize the DevOps and FinOps findings above into a crisp executive Slack report "
                "with: (1) Root Cause / Status, (2) Monthly & Hourly Cost Impact ($), and (3) Safe Next Action."
            )
        )
        final = model.invoke([summary_prompt] + state["messages"])
        return {"messages": [final]}

    workflow = StateGraph(AgentState)
    workflow.add_node("supervisor", supervisor_node)
    workflow.add_node("devops_agent", run_devops)
    workflow.add_node("finops_agent", run_finops)
    workflow.add_node("synthesize", synthesize_node)

    workflow.add_edge(START, "supervisor")
    workflow.add_conditional_edges(
        "supervisor",
        lambda s: s["next_worker"],
        {
            "devops_agent": "devops_agent",
            "finops_agent": "finops_agent",
            "FINISH": "synthesize",
        },
    )
    workflow.add_edge("devops_agent", "supervisor")
    workflow.add_edge("finops_agent", "supervisor")
    workflow.add_edge("synthesize", END)

    return workflow.compile()
