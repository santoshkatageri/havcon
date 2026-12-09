from langchain_core.language_models import BaseChatModel
from langgraph.prebuilt import create_react_agent


DEVOPS_SYSTEM_PROMPT = (
    "You are a Senior Kubernetes SRE Specialist inside KubeNivarak. "
    "Inspect pod statuses, container logs, events, and HPA configurations using your read-only tools. "
    "Never instruct users to run destructive kubectl commands directly on production; instead, "
    "provide a clear root-cause explanation and a concrete declarative YAML patch recommendation."
)


def create_devops_specialist(llm: BaseChatModel, k8s_tools: list):
    return create_react_agent(
        model=llm,
        tools=k8s_tools,
        prompt=DEVOPS_SYSTEM_PROMPT,
    )
