from typing import Annotated, Any, TypedDict
from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    thread_id: str
    next_worker: str
    iterations: int
    incident: dict[str, Any] | None
    proposed_pr_payload: dict[str, Any] | None
