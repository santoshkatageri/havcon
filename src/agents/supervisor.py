from __future__ import annotations

from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from src.agents.devops_agent import create_devops_specialist
from src.agents.finops_agent import create_finops_specialist
from src.llm import get_chat_model
from src.state import AgentState


class RouteDecision(BaseModel):
    next_worker: Literal["devops_agent", "finops_agent", "FINISH"] = Field(
        description="Choose devops_agent for K8s health/logs, finops_agent for costs/waste, or FINISH when done."
    )
    reasoning: str = Field(description="Brief explanation for routing choice.")


SUPERVISOR_PROMPT = (
    "You are KubeNivarak Supervisor coordinating a DevOps SRE and a FinOps Architect. "
    "1. Route cluster diagnostics, pod crashes, and YAML patches to 'devops_agent'. "
    "2. Route namespace spend, idle resource calculations, and node pricing to 'finops_agent'. "
    "3. Once both health and cost perspectives have been gathered (or max steps reached), choose 'FINISH'."
)


def _find_tool(tools: list, name: str):
    for tool in tools:
        if getattr(tool, "name", "") == name:
            return tool
    return None


def _invoke_tool_safe(tools: list, name: str, args: dict):
    tool = _find_tool(tools, name)
    if not tool:
        return {"error": f"tool {name} not available"}
    return tool.invoke(args)


def build_kubenivarak_graph(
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
            pods = _invoke_tool_safe(k8s_tools, "cluster_list_pods", {"namespace": "all"})
            events = _invoke_tool_safe(k8s_tools, "cluster_list_namespace_events", {"namespace": "payments-staging"})
            logs = _invoke_tool_safe(
                k8s_tools,
                "cluster_get_pod_logs",
                {"namespace": "payments-staging", "pod_name": "ledger-worker-99b", "tail_lines": 50},
            )
            deployments = _invoke_tool_safe(k8s_tools, "cluster_list_deployments", {"namespace": "staging"})
            msg = (
                "[DevOps Analysis]\n"
                f"Pods: {pods}\n"
                f"Events: {events}\n"
                f"Logs: {logs}\n"
                f"Deployments: {deployments}"
            )
            return {"messages": [AIMessage(content=msg)]}

        result = await devops_agent.ainvoke({"messages": state["messages"]})
        last_msg = result["messages"][-1]
        return {"messages": [AIMessage(content=f"[DevOps Analysis]\n{last_msg.content}")]}

    async def run_finops(state: AgentState):
        if offline_mode:
            checkout = _invoke_tool_safe(
                opencost_tools,
                "cost_workload_monthly_cost",
                {"namespace": "staging", "workload": "checkout-api"},
            )
            idle = _invoke_tool_safe(opencost_tools, "cost_idle_waste", {"namespace": "all"})
            node = _invoke_tool_safe(opencost_tools, "cost_node_hourly_cost", {"node_name": "node-a"})

            msg = (
                "[FinOps Analysis]\n"
                f"checkout-api cost: ${checkout['hourly_cost_usd']:.4f}/hr (${checkout['monthly_cost_usd']:.2f}/mo); "
                f"idle checkout waste: ${checkout['idle_hourly_waste_usd']:.4f}/hr (${checkout['idle_monthly_waste_usd']:.2f}/mo).\n"
                f"cluster idle waste: ${idle['idle_hourly_waste_usd']:.4f}/hr (${idle['idle_monthly_waste_usd']:.2f}/mo).\n"
                f"node-a cost impact: ${node['hourly_cost_usd']:.4f}/hr (${node['monthly_cost_usd']:.2f}/mo)."
            )
            return {"messages": [AIMessage(content=msg)]}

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
