from langchain_openai import ChatOpenAI

from src.config import settings
from src.llm import OfflineDeterministicChatModel, get_chat_model


def test_no_key_uses_offline_model(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "")
    assert isinstance(get_chat_model(), OfflineDeterministicChatModel)


def test_key_uses_configured_openai_compatible_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.test/v1")
    monkeypatch.setattr(settings, "llm_model", "qwen/qwen3.8-flash")
    model = get_chat_model()
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "qwen/qwen3.8-flash"
    assert model.openai_api_base == "https://example.test/v1"


def test_default_model_is_qwen_not_gpt():
    assert settings.llm_model.startswith("qwen/")
    assert settings.llm_base_url == "https://api.ai.kodekloud.com/v1"
