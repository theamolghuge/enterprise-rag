"""Request and response bodies.

No request model accepts `tenant_id` or `role_level`. Those come from the verified token
and nowhere else; accepting them here would hand a client the keys to another tenant.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=10, ge=1, le=50)


class SearchHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    ordinal: int
    content: str
    score: float
    semantic_rank: int | None
    keyword_rank: int | None
    citation: str


class SearchResponse(BaseModel):
    query: str
    count: int
    results: list[SearchHit]


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)


class CitationOut(BaseModel):
    index: int
    chunk_id: UUID
    document_id: UUID
    document_title: str
    ordinal: int


class ChatResponse(BaseModel):
    message: str
    citations: list[CitationOut]
    searches: int
    retrieved: int
    grounded: bool
    """False when no search returned anything, so a caller can flag an ungrounded answer."""
    finish_reason: str
    steps: int


class IngestionAccepted(BaseModel):
    job_id: UUID
    status: str
    title: str


class DocumentSummary(BaseModel):
    id: UUID
    title: str
    role_level: int
    """The clearance this document was uploaded at: it is visible only at or above this."""
    source_uri: str
    chunk_count: int
    created_at: datetime


class DocumentList(BaseModel):
    count: int
    documents: list[DocumentSummary]


class JobStatus(BaseModel):
    job_id: UUID
    status: str
    title: str
    source_uri: str
    attempts: int
    chunk_count: int | None
    document_id: UUID | None
    error: str | None
    created_at: datetime
    updated_at: datetime
