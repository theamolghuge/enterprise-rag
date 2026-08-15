"""The ingestion task.

The principal travels in the task message because the worker cannot read the job row
without one -- RLS hides it. That makes the broker an internal trust boundary: only the
API, which derives tenant and role from a verified JWT, may enqueue. It is not a hole in
the model, because `run_job` re-checks the claimed job against the bound principal, so a
message naming the wrong tenant finds no job and does nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from app.db import Principal
from app.embeddings import TransientEmbeddingError, get_embedder
from app.ingestion.celery_app import celery_app, get_pool, run_async
from app.ingestion.jobs import run_job
from app.ingestion.pipeline import TransientIngestionError


@celery_app.task(
    bind=True,
    name="ingestion.ingest_document",
    autoretry_for=(TransientIngestionError, TransientEmbeddingError),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=5,
)
def ingest_document(
    self,
    job_id: str,
    path: str,
    tenant_id: str,
    role_level: int,
    user_id: str,
) -> dict[str, Any]:
    principal = Principal(
        user_id=UUID(user_id), tenant_id=UUID(tenant_id), role_level=role_level
    )
    return run_async(_ingest(UUID(job_id), Path(path), principal))


async def _ingest(job_id: UUID, path: Path, principal: Principal) -> dict[str, Any]:
    pool = await get_pool()
    embedder = get_embedder()
    async with pool.acquire() as conn:
        result = await run_job(conn, principal, job_id, path, embedder)
    return {
        "job_id": str(job_id),
        "document_id": str(result.document_id),
        "chunk_count": result.chunk_count,
        "already_present": result.already_present,
    }
