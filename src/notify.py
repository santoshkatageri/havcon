from __future__ import annotations

import json
import logging
from typing import Any

from slack_sdk import WebClient

from src.config import settings

logger = logging.getLogger(__name__)


def post_proposal(blocks: list[dict[str, Any]], text: str) -> bool:
    """Post a proposal to SLACK_ALERT_CHANNEL. Returns True if it was sent.

    Without a bot token (or with HAVCON_DRY_RUN=1) the would-be message is printed
    instead, so offline/dev runs stay observable without touching Slack.
    """
    if settings.havcon_dry_run or not settings.slack_bot_token.strip():
        print(f"DRY-RUN Slack message to {settings.slack_alert_channel}: {text}")
        print(json.dumps(blocks, indent=2))
        return False
    WebClient(token=settings.slack_bot_token).chat_postMessage(
        channel=settings.slack_alert_channel, text=text, blocks=blocks
    )
    return True
