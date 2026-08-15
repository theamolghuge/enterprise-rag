"""Embedding providers.

Two implementations behind one interface. `OpenAIEmbedder` is what production uses.
`HashingEmbedder` produces deterministic pseudo-embeddings with no network call, which is
what lets the ingestion tests run offline and give the same answer every time; it carries
no semantic meaning and must never be used to build a real corpus.

Failures are classified. A rate limit or a 503 is transient and worth retrying with
backoff; a malformed request or a rejected key is permanent and retrying only burns quota.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import random
from typing import Protocol, Sequence

from app.config import EMBEDDING_DIM, get_settings
from app.openai_errors import is_quota_exhausted


class TransientEmbeddingError(RuntimeError):
    pass


class PermanentEmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    dimensions: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Deterministic, offline, and meaningless. Same text always yields the same unit
    vector, so tests can assert on ordering without a network call."""

    def __init__(self, dimensions: int = EMBEDDING_DIM) -> None:
        self.dimensions = dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed)
        values = [rng.gauss(0.0, 1.0) for _ in range(self.dimensions)]
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        return [v / norm for v in values]


class OpenAIEmbedder:
    """Batched embeddings with bounded exponential backoff on transient failures."""

    def __init__(
        self,
        model: str,
        api_key: str,
        dimensions: int = EMBEDDING_DIM,
        batch_size: int = 64,
        max_attempts: int = 5,
    ) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self.dimensions = dimensions
        self.batch_size = batch_size
        self.max_attempts = max_attempts
        self._client = AsyncOpenAI(api_key=api_key)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            vectors.extend(await self._embed_batch(batch))
        return vectors

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        from openai import APIConnectionError, APIStatusError, RateLimitError

        for attempt in range(1, self.max_attempts + 1):
            try:
                response = await self._client.embeddings.create(
                    model=self.model, input=batch
                )
            except RateLimitError as exc:
                if is_quota_exhausted(exc):
                    raise PermanentEmbeddingError(
                        "OpenAI rejected the request: the account has no credits "
                        "remaining. Add credits, or set EMBEDDING_PROVIDER=hashing for "
                        "offline development. Retrying cannot help."
                    ) from exc
                await self._backoff(attempt, exc)
            except APIConnectionError as exc:
                await self._backoff(attempt, exc)
            except APIStatusError as exc:
                if exc.status_code < 500:
                    raise PermanentEmbeddingError(str(exc)) from exc
                await self._backoff(attempt, exc)
            else:
                # The API may return items out of order; `index` is authoritative.
                ordered = sorted(response.data, key=lambda item: item.index)
                vectors = [item.embedding for item in ordered]
                self._check_shape(vectors, len(batch))
                return vectors

        raise TransientEmbeddingError("unreachable")

    async def _backoff(self, attempt: int, exc: Exception) -> None:
        if attempt >= self.max_attempts:
            raise TransientEmbeddingError(
                f"embedding failed after {attempt} attempts: {exc}"
            ) from exc
        delay = min(2.0**attempt, 30.0) * (0.5 + random.random())
        await asyncio.sleep(delay)

    def _check_shape(self, vectors: list[list[float]], expected: int) -> None:
        if len(vectors) != expected:
            raise PermanentEmbeddingError(
                f"expected {expected} embeddings, received {len(vectors)}"
            )
        for vector in vectors:
            if len(vector) != self.dimensions:
                raise PermanentEmbeddingError(
                    f"model returned {len(vector)} dimensions, "
                    f"schema expects {self.dimensions}"
                )


def get_embedder() -> Embedder:
    settings = get_settings()
    provider = settings.embedding_provider.lower()

    if provider in {"hashing", "fake"}:
        return HashingEmbedder()
    if provider == "openai":
        if not settings.openai_api_key:
            raise PermanentEmbeddingError(
                "OPENAI_API_KEY is not set; set it, or set EMBEDDING_PROVIDER=hashing "
                "for offline development"
            )
        return OpenAIEmbedder(
            model=settings.embedding_model,
            api_key=settings.openai_api_key,
            batch_size=settings.embedding_batch_size,
        )
    raise PermanentEmbeddingError(f"unknown EMBEDDING_PROVIDER '{provider}'")
