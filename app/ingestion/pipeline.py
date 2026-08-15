"""Parse, chunk, embed, and store one document.

The write is a single transaction: a document and every one of its chunks commit together
or not at all. Anything less would leave a half-embedded document partially searchable,
which reads to the user as the system quietly losing half a file.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import asyncpg

from app.chunking import chunk_document
from app.config import get_settings
from app.db import Principal, principal_transaction
from app.embeddings import Embedder, TransientEmbeddingError
from app.parsers import EmptyDocumentError, UnsupportedDocumentError, extract_text


class TransientIngestionError(RuntimeError):
    """Worth retrying: a network blip, a rate limit, a database that just failed over."""


class PermanentIngestionError(RuntimeError):
    """Retrying cannot help: an unreadable file, or a write the caller is not allowed."""


@dataclass(frozen=True)
class IngestionResult:
    document_id: UUID
    chunk_count: int
    already_present: bool


INSERT_DOCUMENT = """
    INSERT INTO documents (tenant_id, role_level, title, source_uri, uploaded_by,
                           content_sha256)
    VALUES ($1, $2, $3, $4, $5, $6)
    ON CONFLICT (tenant_id, content_sha256) DO NOTHING
    RETURNING id
"""

SELECT_DOCUMENT_BY_HASH = """
    SELECT id, (SELECT count(*) FROM chunks c WHERE c.document_id = d.id) AS chunk_count
    FROM documents d
    WHERE tenant_id = $1 AND content_sha256 = $2
"""

INSERT_CHUNK = """
    INSERT INTO chunks (document_id, tenant_id, role_level, ordinal, content, embedding)
    VALUES ($1, $2, $3, $4, $5, $6)
"""


async def ingest_file(
    conn: asyncpg.Connection,
    principal: Principal,
    *,
    path: Path,
    embedder: Embedder,
    title: str | None = None,
    source_uri: str | None = None,
) -> IngestionResult:
    settings = get_settings()

    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PermanentIngestionError(f"cannot read {path}: {exc}") from exc

    digest = hashlib.sha256(data).digest()

    try:
        text = extract_text(path, data)
    except (UnsupportedDocumentError, EmptyDocumentError) as exc:
        raise PermanentIngestionError(str(exc)) from exc

    chunks = chunk_document(
        text,
        target_chars=settings.chunk_target_chars,
        max_chars=settings.chunk_max_chars,
        overlap_chars=settings.chunk_overlap_chars,
    )
    if not chunks:
        raise PermanentIngestionError(f"{path.name} produced no chunks")

    # Embedding happens before the transaction opens. It is the slow, failure-prone step,
    # and holding a database transaction across a network call to a third party would pin
    # a connection for the duration and widen every lock window in the pool.
    try:
        vectors = await embedder.embed([chunk.content for chunk in chunks])
    except TransientEmbeddingError as exc:
        raise TransientIngestionError(str(exc)) from exc

    if len(vectors) != len(chunks):
        raise PermanentIngestionError(
            f"embedder returned {len(vectors)} vectors for {len(chunks)} chunks"
        )

    async with principal_transaction(conn, principal) as tx:
        try:
            document_id = await tx.fetchval(
                INSERT_DOCUMENT,
                principal.tenant_id,
                principal.role_level,
                title or path.stem,
                source_uri or str(path),
                principal.user_id,
                digest,
            )
        except asyncpg.exceptions.InsufficientPrivilegeError as exc:
            raise PermanentIngestionError(
                "row-level security rejected the write; the principal may not write to "
                f"tenant {principal.tenant_id} at role level {principal.role_level}"
            ) from exc

        if document_id is None:
            return await _already_ingested(tx, principal, digest, path)

        await tx.executemany(
            INSERT_CHUNK,
            [
                (
                    document_id,
                    principal.tenant_id,
                    principal.role_level,
                    chunk.ordinal,
                    chunk.content,
                    vector,
                )
                for chunk, vector in zip(chunks, vectors)
            ],
        )

    return IngestionResult(
        document_id=document_id, chunk_count=len(chunks), already_present=False
    )


async def _already_ingested(
    conn: asyncpg.Connection, principal: Principal, digest: bytes, path: Path
) -> IngestionResult:
    """The content hash collided, so this file is already in the corpus. Treat it as
    success: Celery delivers at least once, and a duplicate delivery must not duplicate
    the corpus."""
    row = await conn.fetchrow(SELECT_DOCUMENT_BY_HASH, principal.tenant_id, digest)
    if row is None:
        # The conflicting row exists but RLS hides it, which means someone already
        # ingested this content at a clearance above the caller's. Silently succeeding
        # would tell the caller their upload is searchable when it is not.
        raise PermanentIngestionError(
            f"{path.name} is already ingested at a higher role level and is not "
            "visible to this principal"
        )
    return IngestionResult(
        document_id=row["id"], chunk_count=row["chunk_count"], already_present=True
    )
