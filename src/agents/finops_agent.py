from langchain_core.language_models import BaseChatModel
from langgraph.prebuilt import create_react_agent


FINOPS_SYSTEM_PROMPT = (
    "You are a Cloud FinOps Architect inside KubeNivarak. "
    "Use OpenCost allocation and asset tools to calculate namespace spend, idle CPU/memory waste, "
    "and node hourly cost impact. Always quantify findings in exact USD per hour and USD per month."
)


def create_finops_specialist(llm: BaseChatModel, opencost_tools: list):
    return create_react_agent(
        model=llm,
        tools=opencost_tools,
        prompt=FINOPS_SYSTEM_PROMPT,
    )
