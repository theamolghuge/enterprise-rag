from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import CurrentConnection, CurrentEmbedder, require_scopes
from app.api.schemas import SearchHit, SearchRequest, SearchResponse
from app.api.security import AuthContext
from app.retrieval import search_for_query

router = APIRouter(tags=["search"])


@router.post("/search", response_model=SearchResponse)
async def search(
    payload: SearchRequest,
    auth: Annotated[AuthContext, Depends(require_scopes("search"))],
    conn: CurrentConnection,
    embedder: CurrentEmbedder,
) -> SearchResponse:
    """Hybrid retrieval scoped to the caller by Row-Level Security.

    The principal comes from the token; the request body cannot influence which tenant or
    clearance is searched.
    """
    hits = await search_for_query(
        conn,
        auth.principal,
        query=payload.query,
        embedder=embedder,
        limit=payload.limit,
    )
    return SearchResponse(
        query=payload.query,
        count=len(hits),
        results=[
            SearchHit(
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                document_title=hit.document_title,
                ordinal=hit.ordinal,
                content=hit.content,
                score=hit.score,
                semantic_rank=hit.semantic_rank,
                keyword_rank=hit.keyword_rank,
                citation=hit.citation,
            )
            for hit in hits
        ],
    )
