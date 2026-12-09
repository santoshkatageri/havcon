from __future__ import annotations

import re
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI

from src.config import settings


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
            def __init__(self):
                self.calls = 0

            def invoke(self, messages):
                self.calls += 1
                if self.calls == 1:
                    return schema(next_worker="devops_agent", reasoning="Need Kubernetes diagnostics first")
                if self.calls == 2:
                    return schema(next_worker="finops_agent", reasoning="Need cost and waste quantification")
                return schema(next_worker="FINISH", reasoning="Both specialist passes complete")

        return _Router()

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        text = "\n".join([m.content for m in messages if isinstance(m.content, str)])

        if "Synthesize the DevOps and FinOps findings" in text:
            dollar_values = re.findall(r"\$\d+(?:\.\d+)?", text)
            monthly = next((v for v in dollar_values if "/mo" in text[text.find(v): text.find(v) + 20]), None)
            if not monthly:
                monthly = dollar_values[-1] if dollar_values else "$0.00"
            hourly = dollar_values[0] if dollar_values else "$0.00"
            summary = (
                "Executive Report\n"
                "1) Root Cause / Status: ledger-worker in payments-staging is in CrashLoopBackOff due to OOMKilled at 512Mi memory limit; "
                "checkout-api in staging is significantly over-provisioned on CPU.\n"
                f"2) Monthly & Hourly Cost Impact ($): detected hourly impact {hourly} and monthly impact {monthly}.\n"
                "3) Safe Next Action: raise ledger-worker memory limits/requests, rightsize checkout-api CPU requests, and open a GitOps PR after approval."
            )
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=summary))])

        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="Offline model response"))])


def get_chat_model() -> BaseChatModel:
    api_key = settings.openai_api_key.strip()
    if api_key:
        return ChatOpenAI(model=settings.openai_model, temperature=0, api_key=api_key)
    return OfflineDeterministicChatModel()
