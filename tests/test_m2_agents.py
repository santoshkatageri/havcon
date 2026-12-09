import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool

from src.agents.supervisor import RouteDecision, build_kubenivarak_graph
from src.llm import OfflineDeterministicChatModel
from src.providers.tools import get_local_provider_tools


@tool
def mock_get_pods(namespace: str) -> str:
    """Return Kubernetes pod statuses and CPU requests."""
    return f"Namespace {namespace}: pod checkout-api-7d9f is Running, requesting 4000m CPU (actual usage: 180m)."


@tool
def mock_get_allocation_costs(namespace: str) -> str:
    """Return OpenCost monthly allocation spend."""
    return f"Namespace {namespace}: checkout-api costs $480.00/month ($410.00/month is idle CPU waste)."


class MockStructuredSupervisorLLM(FakeListChatModel):
    def __init__(self):
        super().__init__(
            responses=[
                "Executive Summary: checkout-api in staging requests 4000m CPU while using 180m, wasting $410.00/month. Recommend patching CPU request to 500m."
            ]
        )

    def with_structured_output(self, schema):
        class _Router:
            def __init__(self):
                self.calls = 0

            def invoke(self, messages):
                self.calls += 1
                if self.calls == 1:
                    return RouteDecision(next_worker="devops_agent", reasoning="Check pod CPU requests")
                if self.calls == 2:
                    return RouteDecision(next_worker="finops_agent", reasoning="Calculate idle cost")
                return RouteDecision(next_worker="FINISH", reasoning="Both specialists completed")

        return _Router()

    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.asyncio
async def test_m2_supervisor_routes_devops_and_finops():
    llm = MockStructuredSupervisorLLM()
    graph = build_kubenivarak_graph(
        k8s_tools=[mock_get_pods],
        opencost_tools=[mock_get_allocation_costs],
        llm=llm,
    )

    result = await graph.ainvoke(
        {
            "messages": [HumanMessage(content="Find idle CPU waste in staging")],
            "thread_id": "test-m2-001",
            "iterations": 0,
        }
    )

    final_output = result["messages"][-1].content
    assert "$410.00/month" in final_output
    assert "500m" in final_output


@pytest.mark.asyncio
async def test_m2_offline_graph_produces_dollar_figures_without_api_key():
    k8s_tools, cost_tools = get_local_provider_tools()
    llm = OfflineDeterministicChatModel()
    graph = build_kubenivarak_graph(k8s_tools=k8s_tools, opencost_tools=cost_tools, llm=llm)

    result = await graph.ainvoke(
        {
            "messages": [HumanMessage(content="Investigate crashing worker and cost impact")],
            "thread_id": "offline-graph-001",
            "iterations": 0,
        }
    )
    summary = result["messages"][-1].content
    assert "$" in summary
    assert "Monthly" in summary
