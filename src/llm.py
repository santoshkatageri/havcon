from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI

from src.config import settings
from src.llm_providers import ANTHROPIC, ProviderProfile, load_profiles, resolve_api_key

logger = logging.getLogger(__name__)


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


def _build(profile: ProviderProfile, api_key: str) -> BaseChatModel:
    if profile.type == ANTHROPIC:
        try:
            from langchain_anthropic import ChatAnthropic
        except ImportError as exc:  # optional extra
            raise RuntimeError("provider type 'anthropic' needs: pip install 'havcon-mvp[anthropic]'") from exc
        kwargs = {"base_url": profile.base_url} if profile.base_url else {}
        return ChatAnthropic(model=profile.model, temperature=0, api_key=api_key, **kwargs)
    # Keyless endpoints (e.g. Ollama) still need a non-empty string for the OpenAI client.
    return ChatOpenAI(model=profile.model, temperature=0, api_key=api_key or "not-needed", base_url=profile.base_url)


def get_chat_model() -> BaseChatModel:
    """Select the model: LLM_PROVIDER names a profile in LLM_PROVIDERS_FILE.

    Falls back to the offline model when nothing is configured or the selected
    profile's key is missing. An unknown profile name or a malformed file raises.
    """
    name = settings.llm_provider.strip()
    if name:
        profiles = load_profiles(settings.llm_providers_file)
        if name not in profiles:
            raise ValueError(f"LLM_PROVIDER '{name}' not found in LLM_PROVIDERS_FILE (have: {sorted(profiles)})")
        profile = profiles[name]
        key = resolve_api_key(profile.api_key_env)
        if profile.api_key_env and not key:
            logger.warning("LLM provider '%s': env var %s is empty; using offline model", name, profile.api_key_env)
            return OfflineDeterministicChatModel()
        return _build(profile, key)

    # Legacy single-endpoint config: used only when all three are set explicitly.
    if settings.llm_api_key.strip() and settings.llm_base_url and settings.llm_model:
        return _build(
            ProviderProfile(model=settings.llm_model, base_url=settings.llm_base_url),
            settings.llm_api_key.strip(),
        )
    missing = [
        n
        for n, v in (
            ("LLM_API_KEY", settings.llm_api_key.strip()),
            ("LLM_BASE_URL", settings.llm_base_url.strip()),
            ("LLM_MODEL", settings.llm_model.strip()),
        )
        if not v
    ]
    logger.warning(
        "LLM not configured (set LLM_PROVIDER, or the legacy %s): using the offline deterministic model.",
        ", ".join(missing),
    )
    return OfflineDeterministicChatModel()
