"""Exercise the Celery task body, not just the pipeline underneath it.

These tests are deliberately synchronous, like a real worker process, so the sync-to-async
bridge in app/ingestion/celery_app.py is on the path. Calling the pipeline directly from an
async test skips that bridge entirely, and the first version of it deadlocked on a
re-entered event loop -- a bug no async test could have seen.
"""

from __future__ import annotations

import asyncpg
import pytest

import app.ingestion.celery_app as worker
from app.db import Principal, connect
from app.ingestion.celery_app import run_async
from app.ingestion.jobs import create_job
from app.ingestion.tasks import ingest_document
from conftest import (
    APP_DSN,
    OWNER_DSN,
    PUBLIC_LEVEL,
    TENANT_A,
    TENANT_B,
    USER_A,
    USER_B,
    as_principal,
)

CALLER = Principal(user_id=USER_A, tenant_id=TENANT_A, role_level=PUBLIC_LEVEL)

DOCUMENT = """# Security Policy

Access reviews run every quarter. Managers must confirm each report's entitlements in
writing before the review closes.

## Offboarding

Accounts are disabled within one hour of a leaver's final shift and deleted after thirty
days.
"""


@pytest.fixture
def worker_runtime():
    """Release the worker's process-global pool and loop, which normally live for the
    lifetime of the process and would otherwise leak into later tests."""
    yield
    if worker._pool is not None:
        run_async(worker._pool.close())
        worker._pool = None
    if worker._loop is not None and not worker._loop.is_closed():
        worker._loop.close()
    worker._loop = None


@pytest.fixture
def document(tmp_path):
    path = tmp_path / "security-policy.md"
    path.write_text(DOCUMENT)
    return path


async def _truncate() -> None:
    owner = await asyncpg.connect(OWNER_DSN)
    try:
        await owner.execute("TRUNCATE ingestion_jobs, chunks, documents CASCADE")
    finally:
        await owner.close()


async def _create_job(caller: Principal, document) -> str:
    conn = await connect(APP_DSN)
    try:
        return str(
            await create_job(
                conn, caller, title="security policy", source_uri=str(document)
            )
        )
    finally:
        await conn.close()


def _task_kwargs(job_id: str, document, caller: Principal) -> dict:
    return {
        "job_id": job_id,
        "path": str(document),
        "tenant_id": str(caller.tenant_id),
        "role_level": caller.role_level,
        "user_id": str(caller.user_id),
    }


def test_task_ingests_and_reports_through_celery(document, worker_runtime):
    run_async(_truncate())
    job_id = run_async(_create_job(CALLER, document))

    outcome = ingest_document.apply(kwargs=_task_kwargs(job_id, document, CALLER)).get()

    assert outcome["job_id"] == job_id
    assert outcome["chunk_count"] >= 1
    assert outcome["already_present"] is False

    async def verify():
        conn = await connect(APP_DSN)
        try:
            async with as_principal(conn, TENANT_A, PUBLIC_LEVEL) as tx:
                job = await tx.fetchrow(
                    "SELECT status, attempts, chunk_count, document_id "
                    "FROM ingestion_jobs WHERE id = $1::uuid",
                    job_id,
                )
                chunks = await tx.fetch(
                    "SELECT ordinal, embedding FROM chunks ORDER BY ordinal"
                )
            return job, chunks
        finally:
            await conn.close()

    job, chunks = run_async(verify())
    assert job["status"] == "succeeded"
    assert job["attempts"] == 1
    assert job["chunk_count"] == len(chunks)
    assert str(job["document_id"]) == outcome["document_id"]
    assert all(len(c["embedding"]) == 1536 for c in chunks)


def test_redelivered_task_does_not_duplicate_the_document(document, worker_runtime):
    """`task_acks_late` means a worker killed mid-task gets the message again."""
    run_async(_truncate())
    job_id = run_async(_create_job(CALLER, document))
    kwargs = _task_kwargs(job_id, document, CALLER)

    first = ingest_document.apply(kwargs=kwargs).get()
    second = ingest_document.apply(kwargs=kwargs).get()

    assert second["already_present"] is True
    assert second["document_id"] == first["document_id"]

    async def count():
        conn = await connect(APP_DSN)
        try:
            async with as_principal(conn, TENANT_A, PUBLIC_LEVEL) as tx:
                return (
                    await tx.fetchval("SELECT count(*) FROM documents"),
                    await tx.fetchval("SELECT count(*) FROM chunks"),
                )
        finally:
            await conn.close()

    documents, chunks = run_async(count())
    assert documents == 1
    assert chunks == first["chunk_count"]


def test_task_message_naming_the_wrong_tenant_ingests_nothing(document, worker_runtime):
    """The broker is trusted to carry the principal, but it is not the last line of
    defence: RLS hides the job row from a mismatched principal."""
    run_async(_truncate())
    job_id = run_async(_create_job(CALLER, document))

    impostor = Principal(user_id=USER_B, tenant_id=TENANT_B, role_level=9)
    result = ingest_document.apply(kwargs=_task_kwargs(job_id, document, impostor))

    assert result.failed()

    async def count():
        conn = await connect(APP_DSN)
        try:
            async with as_principal(conn, TENANT_B, 9, USER_B) as tx:
                return await tx.fetchval("SELECT count(*) FROM documents")
        finally:
            await conn.close()

    assert run_async(count()) == 0
