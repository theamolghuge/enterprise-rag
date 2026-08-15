from __future__ import annotations

import math

import pytest

from app.config import EMBEDDING_DIM
from app.embeddings import (
    HashingEmbedder,
    PermanentEmbeddingError,
    get_embedder,
)


async def test_hashing_embedder_matches_the_schema_dimension():
    vectors = await HashingEmbedder().embed(["one", "two"])
    assert len(vectors) == 2
    assert all(len(v) == EMBEDDING_DIM for v in vectors)


async def test_hashing_embedder_is_deterministic_across_instances():
    first = await HashingEmbedder().embed(["stable input"])
    second = await HashingEmbedder().embed(["stable input"])
    assert first == second


async def test_hashing_embedder_separates_different_texts():
    a, b = await HashingEmbedder().embed(["expenses policy", "payroll schedule"])
    cosine = sum(x * y for x, y in zip(a, b))
    assert abs(cosine) < 0.2


async def test_hashing_embedder_returns_unit_vectors():
    (vector,) = await HashingEmbedder().embed(["normalize me"])
    assert math.sqrt(sum(v * v for v in vector)) == pytest.approx(1.0)


async def test_empty_batch_is_not_an_error():
    assert await HashingEmbedder().embed([]) == []


def test_get_embedder_honours_the_provider_setting(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("EMBEDDING_PROVIDER", "hashing")
    get_settings.cache_clear()
    assert isinstance(get_embedder(), HashingEmbedder)
    get_settings.cache_clear()


def test_openai_provider_without_a_key_fails_with_a_usable_message(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("EMBEDDING_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()
    with pytest.raises(PermanentEmbeddingError, match="OPENAI_API_KEY"):
        get_embedder()
    get_settings.cache_clear()


def test_unknown_provider_is_rejected(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("EMBEDDING_PROVIDER", "word2vec")
    get_settings.cache_clear()
    with pytest.raises(PermanentEmbeddingError, match="unknown"):
        get_embedder()
    get_settings.cache_clear()
