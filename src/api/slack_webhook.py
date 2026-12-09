from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from threading import Lock
from typing import Any, Callable

from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from slack_sdk import WebClient

from src.agents.supervisor import build_kubenivarak_graph
from src.api.github_pr import create_gitops_remediation_pr
from src.config import settings
from src.db import log_audit_event, read_and_archive_proposal
from src.mcp_client import load_cluster_tools

app = FastAPI(title="KubeNivarak Human-in-the-Loop Gateway")
logger = logging.getLogger(__name__)

_processed_action_ids: set[int] = set()
_action_lock = Lock()


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


def _should_allow_unsigned() -> bool:
    return settings.slack_signing_secret.strip() == "" and settings.kubenivarak_allow_unsigned == 1


def _verify_slack_signature(raw_body: bytes, timestamp: str | None, signature: str | None):
    secret = settings.slack_signing_secret.strip()
    if not secret:
        if _should_allow_unsigned():
            return
        raise HTTPException(status_code=401, detail="Slack signature verification is required")

    if not timestamp or not signature:
        raise HTTPException(status_code=401, detail="Missing Slack signature headers")

    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid Slack timestamp") from exc

    if abs(int(time.time()) - ts) > 300:
        raise HTTPException(status_code=401, detail="Slack request timestamp outside replay window")

    basestring = f"v0:{timestamp}:{raw_body.decode('utf-8')}"
    digest = hmac.new(secret.encode("utf-8"), basestring.encode("utf-8"), hashlib.sha256).hexdigest()
    expected = f"v0={digest}"
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid Slack signature")


async def _run_graph_for_text(text: str) -> str:
    k8s_tools, opencost_tools = await load_cluster_tools()
    graph = build_kubenivarak_graph(k8s_tools, opencost_tools)
    from langchain_core.messages import HumanMessage

    result = await graph.ainvoke(
        {
            "messages": [HumanMessage(content=text)],
            "thread_id": f"slack-{int(time.time())}",
            "iterations": 0,
        }
    )
    return result["messages"][-1].content


def _send_slack_reply(channel: str, text: str):
    if settings.slack_bot_token.strip():
        WebClient(token=settings.slack_bot_token).chat_postMessage(channel=channel, text=text)
    else:
        logger.info("Offline Slack mode: channel=%s text=%s", channel, text)


def process_slack_action_payload(
    data: dict[str, Any],
    pr_creator: Callable[[dict[str, Any], str], str] | None = None,
) -> dict[str, Any]:
    if pr_creator is None:
        pr_creator = create_gitops_remediation_pr

    user_id = data.get("user", {}).get("id", "unknown")
    actions = data.get("actions", [])
    if not actions:
        raise HTTPException(status_code=400, detail="No actions found in Slack payload")

    action = actions[0]
    action_id = action.get("action_id")
    msg_id = int(action.get("value"))

    with _action_lock:
        already_processed = msg_id in _processed_action_ids
        if not already_processed and action_id == "approve_remediation":
            _processed_action_ids.add(msg_id)

    if already_processed and action_id == "approve_remediation":
        return {
            "response_type": "ephemeral",
            "replace_original": False,
            "text": f"Proposal #{msg_id} was already approved. Duplicate click ignored.",
        }

    proposal = read_and_archive_proposal(msg_id)
    if not proposal:
        return {
            "response_type": "ephemeral",
            "replace_original": False,
            "text": f"Proposal #{msg_id} was already processed or expired.",
        }

    thread_id = proposal["thread_id"]

    if action_id == "reject_remediation":
        log_audit_event(
            thread_id=thread_id,
            actor=f"user:{user_id}",
            action_type="rejected",
            payload={"pgmq_msg_id": msg_id},
        )
        return {
            "response_type": "in_channel",
            "replace_original": False,
            "text": f"Remediation proposal #{msg_id} rejected by <@{user_id}>. No PR created.",
        }

    if action_id == "approve_remediation":
        log_audit_event(
            thread_id=thread_id,
            actor=f"user:{user_id}",
            action_type="approved",
            payload={"pgmq_msg_id": msg_id},
        )
        pr_url = pr_creator(proposal=proposal, approved_by=f"slack:{user_id}")
        log_audit_event(
            thread_id=thread_id,
            actor="system",
            action_type="pr_opened",
            payload={"pgmq_msg_id": msg_id, "pr_url": pr_url},
        )
        return {
            "response_type": "in_channel",
            "replace_original": True,
            "text": f"Approved by <@{user_id}>! GitOps Pull Request created: {pr_url}",
        }

    raise HTTPException(status_code=400, detail=f"Unsupported action_id: {action_id}")


@app.post("/slack/events")
async def slack_events(request: Request):
    raw_body = await request.body()
    _verify_slack_signature(
        raw_body=raw_body,
        timestamp=request.headers.get("X-Slack-Request-Timestamp"),
        signature=request.headers.get("X-Slack-Signature"),
    )

    data = json.loads(raw_body.decode("utf-8"))

    if data.get("type") == "url_verification":
        return {"challenge": data.get("challenge", "")}

    if data.get("type") == "event_callback":
        event = data.get("event", {})
        event_type = event.get("type")
        text = event.get("text", "")
        channel = event.get("channel")
        if event_type in {"app_mention", "message"} and text and channel:
            reply = await _run_graph_for_text(text)
            _send_slack_reply(channel=channel, text=reply)
            return {"ok": True}
        return {"ok": True, "ignored": True}

    return {"ok": True}


@app.post("/slack/actions")
async def slack_interactive_action(request: Request):
    raw_body = await request.body()
    _verify_slack_signature(
        raw_body=raw_body,
        timestamp=request.headers.get("X-Slack-Request-Timestamp"),
        signature=request.headers.get("X-Slack-Signature"),
    )

    form = parse_qs(raw_body.decode("utf-8"))
    payload_values = form.get("payload")
    if not payload_values:
        raise HTTPException(status_code=400, detail="Missing payload form field")

    data = json.loads(payload_values[0])
    return process_slack_action_payload(data)
