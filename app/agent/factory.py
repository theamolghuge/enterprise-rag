"""Chooses the LLM client from configuration.

Three providers, one protocol. `openai` and `openrouter` are the same client with a different
base URL, because OpenRouter speaks the OpenAI wire format; `canned` is the offline stub.

Whatever the provider, the model must support tool calling. The agent retrieves by asking for
a tool call, so a model without that capability cannot search and will answer ungrounded from
its own recall — which is the one failure this system exists to prevent. OpenRouter publishes
the capability per model: check `supported_parameters` for `tools` at
https://openrouter.ai/api/v1/models before switching `LLM_MODEL`.
"""

from __future__ import annotations

from app.agent.llm import (
    CannedLLMClient,
    LLMClient,
    OpenAIChatClient,
    PermanentLLMError,
)
from app.config import get_settings

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def get_llm_client() -> LLMClient:
    settings = get_settings()
    provider = settings.llm_provider.lower()

    if provider == "canned":
        return CannedLLMClient()

    if provider == "openai":
        if not settings.openai_api_key:
            raise PermanentLLMError(
                "OPENAI_API_KEY is not set; the agent needs a real model. Set "
                "LLM_PROVIDER=canned to exercise the streaming path offline. Retrieval "
                "and ingestion work without either."
            )
        return OpenAIChatClient(
            model=settings.llm_model,
            api_key=settings.openai_api_key,
            temperature=settings.llm_temperature,
            base_url=settings.llm_base_url,
        )

    if provider == "openrouter":
        if not settings.openrouter_api_key:
            raise PermanentLLMError(
                "OPENROUTER_API_KEY is not set; the agent needs a real model. Set "
                "LLM_PROVIDER=canned to exercise the streaming path offline. Retrieval "
                "and ingestion work without either."
            )
        return OpenAIChatClient(
            model=settings.llm_model,
            api_key=settings.openrouter_api_key,
            temperature=settings.llm_temperature,
            base_url=settings.llm_base_url or OPENROUTER_BASE_URL,
            # OpenRouter attributes traffic to an app by these headers. They are optional
            # and carry no credentials.
            default_headers={
                "HTTP-Referer": "http://localhost:3000",
                "X-Title": "Enterprise RAG",
            },
        )

    raise PermanentLLMError(
        f"unknown LLM_PROVIDER '{provider}'; expected one of: openai, openrouter, canned"
    )
