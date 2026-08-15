"""Provider selection.

The interesting property is that OpenRouter reuses the OpenAI client against a different base
URL, so a mistake here is silent: the wrong key or the default host would still build a
working-looking client that fails only on the first real request.
"""

from __future__ import annotations

import pytest

from app.agent.factory import OPENROUTER_BASE_URL, get_llm_client
from app.agent.llm import CannedLLMClient, OpenAIChatClient, PermanentLLMError
from app.config import get_settings


@pytest.fixture(autouse=True)
def fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_canned_needs_no_credentials(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "canned")
    assert isinstance(get_llm_client(), CannedLLMClient)


def test_openrouter_uses_its_own_key_and_base_url(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("LLM_MODEL", "inclusionai/ling-3.0-tiny:free")
    # An OpenAI key must not be mistaken for an OpenRouter one.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")

    client = get_llm_client()

    assert isinstance(client, OpenAIChatClient)
    assert client.model == "inclusionai/ling-3.0-tiny:free"
    assert str(client._client.base_url).rstrip("/") == OPENROUTER_BASE_URL
    assert client._client.api_key == "sk-or-test"


def test_openrouter_without_its_key_fails_loudly(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")

    with pytest.raises(PermanentLLMError, match="OPENROUTER_API_KEY"):
        get_llm_client()


def test_openai_keeps_its_default_host(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    client = get_llm_client()

    assert "openai.com" in str(client._client.base_url)


def test_an_explicit_base_url_overrides_the_provider_default(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")

    client = get_llm_client()

    assert str(client._client.base_url).rstrip("/") == "http://localhost:11434/v1"


def test_an_unknown_provider_names_the_valid_ones(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    with pytest.raises(PermanentLLMError, match="openai, openrouter, canned"):
        get_llm_client()
