"""Configuration precedence, including the traps that only appear once .env is loaded."""

from __future__ import annotations

import pytest

from app.config import DEV_JWT_SECRET, get_settings


@pytest.fixture(autouse=True)
def fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_an_empty_jwt_secret_falls_back_to_the_development_value(monkeypatch):
    """.env.example ships `JWT_SECRET=` empty. Treating that as a real key would sign every
    token with an empty secret, so the README's `cp .env.example .env` must stay usable."""
    monkeypatch.setenv("JWT_SECRET", "")
    assert get_settings().jwt_secret == DEV_JWT_SECRET


def test_a_real_jwt_secret_is_used_verbatim(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "a" * 40)
    assert get_settings().jwt_secret == "a" * 40


def test_an_empty_openai_key_reads_as_absent(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert get_settings().openai_api_key is None


def test_the_dev_token_endpoint_defaults_to_disabled(monkeypatch):
    monkeypatch.delenv("ENABLE_DEV_TOKEN_ENDPOINT", raising=False)
    assert get_settings().enable_dev_token_endpoint is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "TRUE", "On"])
def test_truthy_spellings_enable_a_flag(monkeypatch, value):
    monkeypatch.setenv("ENABLE_DEV_TOKEN_ENDPOINT", value)
    assert get_settings().enable_dev_token_endpoint is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off", "", "maybe"])
def test_anything_else_leaves_it_disabled(monkeypatch, value):
    monkeypatch.setenv("ENABLE_DEV_TOKEN_ENDPOINT", value)
    assert get_settings().enable_dev_token_endpoint is False


def test_cors_origins_parse_as_a_trimmed_list(monkeypatch):
    monkeypatch.setenv(
        "CORS_ORIGINS", "http://localhost:3000, https://app.example ,, "
    )
    assert get_settings().cors_origins == (
        "http://localhost:3000",
        "https://app.example",
    )
