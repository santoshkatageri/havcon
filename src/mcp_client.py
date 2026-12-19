from __future__ import annotations

import logging

from langchain_mcp_adapters.client import MultiServerMCPClient

from src.config import settings
from src.providers.tools import get_local_provider_tools
from src.scope import scope_tools

logger = logging.getLogger(__name__)


def _transport_for(url: str) -> str:
    """``.../sse`` endpoints speak SSE; anything else (e.g. ``.../mcp``) is streamable HTTP."""
    return "sse" if url.rstrip("/").endswith("/sse") else "streamable_http"


async def _try_load_server_tools(server_name: str, server_url: str) -> list:
    client = MultiServerMCPClient(
        {
            server_name: {
                "url": server_url,
                "transport": _transport_for(server_url),
            }
        }
    )
    tools = await client.get_tools()
    return list(tools)


async def load_cluster_tools():
    local_k8s_tools, local_opencost_tools = get_local_provider_tools()

    k8s_tools = local_k8s_tools
    opencost_tools = local_opencost_tools

    try:
        k8s_tools = await _try_load_server_tools("kubernetes", settings.k8s_mcp_url)
    except Exception as exc:
        logger.warning("Kubernetes MCP unavailable; using local cluster tools fallback: %s", exc)

    try:
        opencost_tools = await _try_load_server_tools("opencost", settings.opencost_mcp_url)
    except Exception as exc:
        logger.warning("OpenCost MCP unavailable; using local cost tools fallback: %s", exc)

    return scope_tools(k8s_tools), scope_tools(opencost_tools)
