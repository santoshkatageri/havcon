from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI

from src.config import settings

log = logging.getLogger(__name__)


class OfflineDeterministicChatModel(BaseChatModel):
    offline_mode: bool = True
    _tool_bindings: list[Any] = []

    @property
    def _llm_type(self) -> str:
        return "offline-deterministic"

    def bind_tools(self, tools, **kwargs):
        clone = self.model_copy(deep=True)
        clone._tool_bindings = list(tools)
        return clone

    def with_structured_output(self, schema):
        class _Router:
            """Routes from the run's own messages, so one compiled graph can serve
            any number of runs (no per-graph call counter)."""

            def invoke(self, messages):
                contents = [str(m.content) for m in messages]
                if not any(c.startswith("[DevOps Analysis]") for c in contents):
                    return schema(next_worker="devops_agent", reasoning="Need Kubernetes diagnostics first")
                if not any(c.startswith("[FinOps Analysis]") for c in contents):
                    return schema(next_worker="finops_agent", reasoning="Need cost and waste quantification")
                return schema(next_worker="FINISH", reasoning="Both specialist passes complete")

        return _Router()

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        text = "\n".join([m.content for m in messages if isinstance(m.content, str)])

        if "Synthesize the DevOps and FinOps findings" in text:
            def line(prefix: str, default: str) -> str:
                for m in messages:
                    if isinstance(m.content, str):
                        for ln in m.content.splitlines():
                            if ln.startswith(prefix):
                                return ln[len(prefix):].strip()
                return default

            summary = (
                "Executive Report\n"
                f"1) Root Cause / Status: {line('Root cause:', 'no crashing workload found')}\n"
                f"2) Monthly & Hourly Cost Impact ($): {line('Cost impact:', 'hourly $0.00, monthly $0.00')}\n"
                f"3) Safe Next Action: {line('Suggested action:', 'no action required')}"
            )
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=summary))])

        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Offline model response"))])


def get_chat_model() -> BaseChatModel:
    """Bring-your-own-key: the real LLM needs LLM_API_KEY, LLM_BASE_URL and LLM_MODEL."""
    api_key = settings.llm_api_key.strip()
    base_url = settings.llm_base_url.strip()
    model = settings.llm_model.strip()
    if api_key and base_url and model:
        return ChatOpenAI(model=model, temperature=0, api_key=api_key, base_url=base_url)
    missing = [n for n, v in (("LLM_API_KEY", api_key), ("LLM_BASE_URL", base_url), ("LLM_MODEL", model)) if not v]
    log.warning(
        "LLM not configured (missing %s): using the offline deterministic model. "
        "Set LLM_API_KEY, LLM_BASE_URL and LLM_MODEL to use your own OpenAI-compatible endpoint.",
        ", ".join(missing),
    )
    return OfflineDeterministicChatModel()
