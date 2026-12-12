import pytest
from langchain_openai import ChatOpenAI

from src.config import settings
from src.llm import OfflineDeterministicChatModel, get_chat_model

PROFILES = """
providers:
  qwen:
    type: openai-compatible
    base_url: https://qwen.example.test/v1
    model: qwen-x
    api_key_env: TEST_QWEN_KEY
  local:
    type: openai-compatible
    base_url: http://localhost:11434/v1
    model: llama-x
  claude:
    type: anthropic
    model: claude-x
    api_key_env: TEST_ANTHROPIC_KEY
"""


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    f = tmp_path / "p.yaml"
    f.write_text(PROFILES)
    monkeypatch.chdir(tmp_path)  # keep a dev .env out of the test
    monkeypatch.setattr(settings, "llm_providers_file", str(f))
    for k in ("llm_provider", "llm_api_key", "llm_base_url", "llm_model"):
        monkeypatch.setattr(settings, k, "")
    return f


def test_nothing_configured_is_offline(profiles):
    assert isinstance(get_chat_model(), OfflineDeterministicChatModel)


def test_no_bundled_defaults():
    assert Settings_defaults() == ("", "", "", "", "")


def Settings_defaults():
    from src.config import Settings

    s = Settings(_env_file=None)
    return (s.llm_provider, s.llm_providers_file, s.llm_api_key, s.llm_base_url, s.llm_model)


def test_openai_compatible_profile(profiles, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "qwen")
    monkeypatch.setenv("TEST_QWEN_KEY", "k")
    m = get_chat_model()
    assert isinstance(m, ChatOpenAI)
    assert m.model_name == "qwen-x" and m.openai_api_base == "https://qwen.example.test/v1"


def test_switching_provider_switches_model(profiles, monkeypatch):
    monkeypatch.setenv("TEST_QWEN_KEY", "k")
    monkeypatch.setattr(settings, "llm_provider", "qwen")
    a = get_chat_model()
    monkeypatch.setattr(settings, "llm_provider", "local")
    b = get_chat_model()
    assert (a.model_name, b.model_name) == ("qwen-x", "llama-x")


def test_keyless_profile_needs_no_key(profiles, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "local")
    assert isinstance(get_chat_model(), ChatOpenAI)


def test_missing_key_falls_back_offline(profiles, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "qwen")
    monkeypatch.delenv("TEST_QWEN_KEY", raising=False)
    assert isinstance(get_chat_model(), OfflineDeterministicChatModel)


def test_key_read_from_dotenv_file(profiles, monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("TEST_QWEN_KEY=from-dotenv\n")
    monkeypatch.delenv("TEST_QWEN_KEY", raising=False)
    monkeypatch.setattr(settings, "llm_provider", "qwen")
    assert isinstance(get_chat_model(), ChatOpenAI)


def test_unknown_provider_raises(profiles, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "nope")
    with pytest.raises(ValueError, match="nope"):
        get_chat_model()


def test_anthropic_profile(profiles, monkeypatch):
    pytest.importorskip("langchain_anthropic")
    from langchain_anthropic import ChatAnthropic

    monkeypatch.setattr(settings, "llm_provider", "claude")
    monkeypatch.setenv("TEST_ANTHROPIC_KEY", "k")
    m = get_chat_model()
    assert isinstance(m, ChatAnthropic) and m.model == "claude-x"


def test_openai_compatible_requires_base_url(tmp_path, monkeypatch):
    f = tmp_path / "bad.yaml"
    f.write_text("providers:\n  x:\n    model: m\n")
    monkeypatch.setattr(settings, "llm_providers_file", str(f))
    monkeypatch.setattr(settings, "llm_provider", "x")
    with pytest.raises(ValueError, match="base_url"):
        get_chat_model()


def test_legacy_triple_still_works(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.test/v1")
    monkeypatch.setattr(settings, "llm_model", "m")
    assert isinstance(get_chat_model(), ChatOpenAI)


def test_legacy_key_alone_is_offline(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_base_url", "")
    monkeypatch.setattr(settings, "llm_model", "")
    assert isinstance(get_chat_model(), OfflineDeterministicChatModel)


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
