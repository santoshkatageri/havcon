import uuid
from langchain_core.messages import HumanMessage
from src.db import log_audit_event


async def run_daily_waste_digest(graph, target_namespace: str = "all") -> dict:
    thread_id = f"digest-{uuid.uuid4().hex[:8]}"
    prompt = (
        f"Audit Kubernetes namespace '{target_namespace}' for over-provisioned CPU/memory requests "
        "and idle pods over the past 24 hours. Calculate exact monthly USD savings and propose a YAML patch."
    )
    result = await graph.ainvoke(
        {
            "messages": [HumanMessage(content=prompt)],
            "thread_id": thread_id,
            "iterations": 0,
        }
    )
    summary = result["messages"][-1].content
    log_audit_event(
        thread_id=thread_id,
        actor="supervisor",
        action_type="daily_digest_generated",
        payload={"namespace": target_namespace, "summary": summary},
    )
    return {"thread_id": thread_id, "summary": summary}
