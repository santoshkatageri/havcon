import pytest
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


def test_no_provider_is_bundled():
    fields = type(settings).model_fields
    assert fields["llm_base_url"].default == ""
    assert fields["llm_model"].default == ""
    assert fields["llm_api_key"].default == ""


@pytest.mark.parametrize("missing", ["llm_api_key", "llm_base_url", "llm_model"])
def test_partial_config_falls_back_to_offline_and_warns(monkeypatch, caplog, missing):
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.test/v1")
    monkeypatch.setattr(settings, "llm_model", "some-model")
    monkeypatch.setattr(settings, missing, "")
    with caplog.at_level("WARNING", logger="src.llm"):
        model = get_chat_model()
    assert isinstance(model, OfflineDeterministicChatModel)
    assert missing.upper() in caplog.text
