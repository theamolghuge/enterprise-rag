"""An exhausted credit balance must fail immediately, not after a retry storm.

Both cases arrive as a 429, so this is the one place the error body has to be inspected. The
cost of getting it wrong is not just latency: an embedding call retries five times with
backoff, and Celery then redelivers the task to repeat the whole thing.
"""

from __future__ import annotations

import time

import httpx
import pytest
from openai import APIConnectionError, RateLimitError

from app.agent.llm import OpenAIChatClient, PermanentLLMError, TransientLLMError
from app.embeddings import OpenAIEmbedder, PermanentEmbeddingError
from app.openai_errors import is_quota_exhausted

# Verbatim from a live account with no credits remaining.
NO_CREDITS = {
    "error": {
        "message": "You have no credits remaining. Add credits to continue using the API.",
        "type": "insufficient_quota",
        "param": None,
        "code": "credit_balance_exhausted",
    }
}
THROTTLED = {
    "error": {
        "message": "Rate limit reached for gpt-4o-mini.",
        "type": "requests",
        "code": "rate_limit_exceeded",
    }
}


def rate_limit(body: dict) -> RateLimitError:
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return RateLimitError(
        body["error"]["message"],
        response=httpx.Response(429, request=request),
        body=body,
    )


def test_an_exhausted_balance_is_recognised():
    assert is_quota_exhausted(rate_limit(NO_CREDITS)) is True


def test_ordinary_throttling_is_not_mistaken_for_it():
    assert is_quota_exhausted(rate_limit(THROTTLED)) is False


def test_an_unrelated_error_is_not_mistaken_for_it():
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    assert is_quota_exhausted(APIConnectionError(request=request)) is False


class _Raises:
    """Stands in for the SDK's client, counting how often it was called."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def create(self, **_kwargs):
        self.calls += 1
        raise self.error


def install_chat_failure(client: OpenAIChatClient, error: Exception) -> _Raises:
    raiser = _Raises(error)
    client._client.chat.completions.create = raiser.create  # type: ignore[method-assign]
    return raiser


async def test_completion_gives_up_at_once_when_credits_are_gone():
    client = OpenAIChatClient(model="gpt-4o-mini", api_key="sk-test", max_attempts=4)
    raiser = install_chat_failure(client, rate_limit(NO_CREDITS))

    started = time.monotonic()
    with pytest.raises(PermanentLLMError, match="no credits"):
        await client._open([{"role": "user", "content": "hi"}], ())

    assert raiser.calls == 1, "a hopeless request must not be retried"
    assert time.monotonic() - started < 1.0, "and must not sleep before failing"


async def test_completion_still_retries_genuine_throttling(monkeypatch):
    client = OpenAIChatClient(model="gpt-4o-mini", api_key="sk-test", max_attempts=3)
    raiser = install_chat_failure(client, rate_limit(THROTTLED))

    # The retry decision is what matters here, not how long the backoff waits.
    slept: list[float] = []

    async def record(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr("app.agent.llm.asyncio.sleep", record)

    with pytest.raises(TransientLLMError) as caught:
        await client._open([{"role": "user", "content": "hi"}], ())

    assert raiser.calls == 3, "throttling should be retried up to the attempt limit"
    assert len(slept) == 2, "with a backoff between attempts"
    assert slept[1] > slept[0], "and the delay should grow"
    assert "no credits" not in str(caught.value)


async def test_embedding_gives_up_at_once_when_credits_are_gone():
    embedder = OpenAIEmbedder(model="text-embedding-3-small", api_key="sk-test")
    raiser = _Raises(rate_limit(NO_CREDITS))
    embedder._client.embeddings.create = raiser.create  # type: ignore[method-assign]

    started = time.monotonic()
    with pytest.raises(PermanentEmbeddingError, match="no credits"):
        await embedder.embed(["some text"])

    assert raiser.calls == 1
    assert time.monotonic() - started < 1.0
