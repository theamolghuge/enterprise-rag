"""Hybrid retrieval over the chunk corpus.

Lives outside the API layer because the Phase 4 agent calls it as a tool with the same
signature the HTTP endpoint uses. Both go through `principal_transaction`, so retrieval is
constrained by Row-Level Security no matter who calls it.

Neither branch of the search carries a tenant or role predicate. That is deliberate: the
policies in db/migrations/0004 are what restrict the result, and tests assert that a query
written this way still cannot cross a tenant boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import asyncpg

from app.config import get_settings
from app.db import Principal, Vector, principal_transaction
from app.embeddings import Embedder

HYBRID_SEARCH_SQL = """
WITH semantic AS (
    SELECT id, document_id, content, ordinal,
           row_number() OVER (ORDER BY embedding <=> $1) AS rank
    FROM chunks
    ORDER BY embedding <=> $1
    LIMIT $3
),
keyword AS (
    SELECT id, document_id, content, ordinal,
           row_number() OVER (ORDER BY word_similarity($2, content) DESC) AS rank
    FROM chunks
    WHERE $2 <% content
    ORDER BY word_similarity($2, content) DESC
    LIMIT $3
),
fused AS (
    SELECT COALESCE(s.id, k.id)                   AS id,
           COALESCE(s.document_id, k.document_id) AS document_id,
           COALESCE(s.content, k.content)         AS content,
           COALESCE(s.ordinal, k.ordinal)         AS ordinal,
           s.rank                                 AS semantic_rank,
           k.rank                                 AS keyword_rank,
           COALESCE(1.0 / ($5 + s.rank), 0)
         + COALESCE(1.0 / ($5 + k.rank), 0)       AS score
    FROM semantic s
    FULL OUTER JOIN keyword k USING (id)
)
SELECT f.id, f.document_id, d.title AS document_title, f.ordinal, f.content,
       f.score, f.semantic_rank, f.keyword_rank
FROM fused f
JOIN documents d ON d.id = f.document_id
ORDER BY f.score DESC, f.id
LIMIT $4
"""


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: UUID
    document_id: UUID
    document_title: str
    ordinal: int
    content: str
    score: float
    semantic_rank: int | None
    keyword_rank: int | None

    @property
    def citation(self) -> str:
        return f"{self.document_title} #{self.ordinal}"


async def hybrid_search(
    conn: asyncpg.Connection,
    principal: Principal,
    *,
    query: str,
    embedding: Vector,
    limit: int = 10,
    candidates: int | None = None,
    rrf_k: int | None = None,
) -> list[RetrievedChunk]:
    """Fuse cosine vector search with trigram keyword search by reciprocal rank.

    Vector search alone misses exact identifiers such as error codes and policy names;
    keyword search alone misses paraphrase. Fusing on rank rather than score means the two
    scales never have to be made comparable.
    """
    settings = get_settings()
    rows = await _fetch(
        conn,
        principal,
        query=query,
        embedding=embedding,
        limit=limit,
        candidates=candidates or settings.retrieval_candidates,
        rrf_k=rrf_k or settings.retrieval_rrf_k,
    )
    return [
        RetrievedChunk(
            chunk_id=row["id"],
            document_id=row["document_id"],
            document_title=row["document_title"],
            ordinal=row["ordinal"],
            content=row["content"],
            score=float(row["score"]),
            semantic_rank=row["semantic_rank"],
            keyword_rank=row["keyword_rank"],
        )
        for row in rows
    ]


async def _fetch(
    conn: asyncpg.Connection,
    principal: Principal,
    *,
    query: str,
    embedding: Vector,
    limit: int,
    candidates: int,
    rrf_k: int,
) -> list[asyncpg.Record]:
    async with principal_transaction(conn, principal) as tx:
        return await tx.fetch(
            HYBRID_SEARCH_SQL, embedding, query, candidates, limit, rrf_k
        )


async def search_for_query(
    conn: asyncpg.Connection,
    principal: Principal,
    *,
    query: str,
    embedder: Embedder,
    limit: int = 10,
) -> list[RetrievedChunk]:
    """Embed the query, then search. The embedding call happens before any transaction
    opens so a pooled connection is never held across a third-party API call."""
    (embedding,) = await embedder.embed([query])
    return await hybrid_search(
        conn, principal, query=query, embedding=embedding, limit=limit
    )
