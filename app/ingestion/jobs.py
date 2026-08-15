"""Ingestion job records: the handle a client polls after an upload returns 202.

Status transitions run in their own transactions, separate from the document write, so a
failure is still recorded after the document transaction rolls back.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import asyncpg

from app.db import Principal, principal_transaction
from app.embeddings import Embedder
from app.ingestion.pipeline import (
    IngestionResult,
    PermanentIngestionError,
    ingest_file,
)

ERROR_TEXT_LIMIT = 2000


async def create_job(
    conn: asyncpg.Connection,
    principal: Principal,
    *,
    title: str,
    source_uri: str,
) -> UUID:
    async with principal_transaction(conn, principal) as tx:
        return await tx.fetchval(
            """
            INSERT INTO ingestion_jobs (tenant_id, role_level, requested_by, title,
                                        source_uri)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
            """,
            principal.tenant_id,
            principal.role_level,
            principal.user_id,
            title,
            source_uri,
        )


async def get_job(
    conn: asyncpg.Connection, principal: Principal, job_id: UUID
) -> asyncpg.Record | None:
    async with principal_transaction(conn, principal) as tx:
        return await tx.fetchrow("SELECT * FROM ingestion_jobs WHERE id = $1", job_id)


async def run_job(
    conn: asyncpg.Connection,
    principal: Principal,
    job_id: UUID,
    path: Path,
    embedder: Embedder,
) -> IngestionResult:
    """Execute a queued job under the uploader's principal.

    The claim step is also an authorization check. The principal arrives in the task
    message, and RLS makes the job row invisible unless that principal matches the tenant
    and clearance recorded when the job was created -- so a task message naming the wrong
    tenant finds no job and fails closed rather than ingesting into someone else's corpus.
    """
    claimed = await _claim(conn, principal, job_id)
    if isinstance(claimed, IngestionResult):
        return claimed

    try:
        # Title and source_uri come from the job, not from `path`. The API spools uploads
        # to a file named after the job id, so deriving them from the path would label
        # every document with a UUID and make citations meaningless.
        result = await ingest_file(
            conn,
            principal,
            path=path,
            embedder=embedder,
            title=claimed.title,
            source_uri=claimed.source_uri,
        )
    except Exception as exc:
        await _mark_failed(conn, principal, job_id, exc)
        raise

    await _mark_succeeded(conn, principal, job_id, result)
    return result


@dataclass(frozen=True)
class _ClaimedJob:
    title: str
    source_uri: str


async def _claim(
    conn: asyncpg.Connection, principal: Principal, job_id: UUID
) -> IngestionResult | _ClaimedJob:
    """Take ownership of a job, or return its result if the work is already done.

    A redelivered message for a finished job is normal under `task_acks_late`, so it
    reports the recorded result instead of failing. `FOR UPDATE` serialises two workers
    racing on the same job: the loser waits, then sees 'succeeded' and returns here.
    """
    async with principal_transaction(conn, principal) as tx:
        job = await tx.fetchrow(
            """
            SELECT status, document_id, chunk_count, title, source_uri
            FROM ingestion_jobs
            WHERE id = $1
            FOR UPDATE
            """,
            job_id,
        )
        if job is None:
            raise PermanentIngestionError(
                f"job {job_id} is not visible to this principal"
            )

        # A succeeded job whose document has since been deleted has document_id set to
        # NULL by the foreign key, and is worth running again.
        if job["status"] == "succeeded" and job["document_id"] is not None:
            return IngestionResult(
                document_id=job["document_id"],
                chunk_count=job["chunk_count"] or 0,
                already_present=True,
            )

        await tx.execute(
            """
            UPDATE ingestion_jobs
            SET status = 'running', attempts = attempts + 1, updated_at = now()
            WHERE id = $1
            """,
            job_id,
        )
    return _ClaimedJob(title=job["title"], source_uri=job["source_uri"])


async def _mark_succeeded(
    conn: asyncpg.Connection,
    principal: Principal,
    job_id: UUID,
    result: IngestionResult,
) -> None:
    async with principal_transaction(conn, principal) as tx:
        await tx.execute(
            """
            UPDATE ingestion_jobs
            SET status = 'succeeded', document_id = $2, chunk_count = $3,
                error = NULL, updated_at = now()
            WHERE id = $1
            """,
            job_id,
            result.document_id,
            result.chunk_count,
        )


async def _mark_failed(
    conn: asyncpg.Connection, principal: Principal, job_id: UUID, exc: Exception
) -> None:
    message = f"{type(exc).__name__}: {exc}"[:ERROR_TEXT_LIMIT]
    async with principal_transaction(conn, principal) as tx:
        await tx.execute(
            """
            UPDATE ingestion_jobs
            SET status = 'failed', error = $2, updated_at = now()
            WHERE id = $1
            """,
            job_id,
            message,
        )
