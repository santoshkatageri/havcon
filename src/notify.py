from __future__ import annotations

import json
import logging
from typing import Any

from slack_sdk import WebClient

from src.config import settings

logger = logging.getLogger(__name__)


def _post(blocks: list[dict[str, Any]] | None, text: str, thread_ts: str | None = None) -> str | None:
    """Post to SLACK_ALERT_CHANNEL; return the message ts, or None if nothing was sent.

    Without a bot token (or with HAVCON_DRY_RUN=1) the would-be message is printed
    instead, so offline/dev runs stay observable without touching Slack.
    """
    if settings.havcon_dry_run or not settings.slack_bot_token.strip():
        print(f"DRY-RUN Slack message to {settings.slack_alert_channel}: {text}")
        if blocks:
            print(json.dumps(blocks, indent=2))
        return None
    kwargs: dict[str, Any] = {"channel": settings.slack_alert_channel, "text": text}
    if blocks:
        kwargs["blocks"] = blocks
    if thread_ts:
        kwargs["thread_ts"] = thread_ts
    response = WebClient(token=settings.slack_bot_token).chat_postMessage(**kwargs)
    return response["ts"] if response is not None and "ts" in response else ""  # "" = sent, ts unknown


def post_proposal(blocks: list[dict[str, Any]], text: str) -> str | None:
    """Post the incident message. Returns its ts (None if only printed)."""
    return _post(blocks, text)


def post_followup(text: str, thread_ts: str | None) -> bool:
    """Post a plain-text follow-up, as a thread reply when the first message's ts is known."""
    return _post(None, text, thread_ts or None) is not None
