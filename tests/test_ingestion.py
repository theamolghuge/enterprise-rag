"""End-to-end ingestion against the real database, with an offline embedder.

The properties worth guarding here are the ones a user notices when they break: a document
never lands half-embedded, a duplicate delivery does not duplicate the corpus, and an
ingestion cannot write outside the uploader's tenant and clearance.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import Principal
from app.embeddings import HashingEmbedder, TransientEmbeddingError
from app.ingestion.jobs import create_job, get_job, run_job
from app.ingestion.pipeline import (
    PermanentIngestionError,
    TransientIngestionError,
    ingest_file,
)
from conftest import (
    PUBLIC_LEVEL,
    SECRET_LEVEL,
    TENANT_A,
    TENANT_B,
    USER_A,
    USER_B,
    as_principal,
    principal,
)

DOCUMENT = """# Expense Policy

Employees may claim travel costs within thirty days of the trip. Receipts are required
for any single item above fifty units of currency.

## Approval

A line manager approves claims up to one thousand. Anything larger routes to finance.

## Exceptions

Client entertainment follows the hospitality policy instead of this one.
"""


@pytest.fixture
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


@pytest.fixture
def document(tmp_path: Path) -> Path:
    path = tmp_path / "expense-policy.md"
    path.write_text(DOCUMENT)
    return path


class FailingEmbedder:
    """Fails partway through, the way a rate limit does mid-document."""

    dimensions = 1536

    async def embed(self, texts):
        raise TransientEmbeddingError("rate limited")


class WrongCountEmbedder:
    dimensions = 1536

    async def embed(self, texts):
        return await HashingEmbedder().embed(list(texts)[:-1])


async def test_ingest_writes_document_and_chunks(app_conn, clean_db, document, embedder):
    result = await ingest_file(
        app_conn, principal(), path=document, embedder=embedder
    )

    assert result.chunk_count > 1
    assert result.already_present is False

    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as tx:
        row = await tx.fetchrow(
            "SELECT title, tenant_id, role_level, content_sha256 FROM documents"
        )
        chunks = await tx.fetch(
            "SELECT ordinal, content, embedding FROM chunks ORDER BY ordinal"
        )

    assert row["title"] == "expense-policy"
    assert row["tenant_id"] == TENANT_A
    assert row["role_level"] == PUBLIC_LEVEL
    assert row["content_sha256"] is not None

    assert len(chunks) == result.chunk_count
    assert [c["ordinal"] for c in chunks] == list(range(len(chunks)))
    assert all(len(c["embedding"]) == 1536 for c in chunks)
    assert any("thirty days" in c["content"] for c in chunks)


async def test_chunks_inherit_tenant_and_role_from_the_uploader(
    app_conn, clean_db, document, embedder
):
    await ingest_file(
        app_conn,
        principal(tenant_id=TENANT_B, role_level=SECRET_LEVEL, user_id=USER_B),
        path=document,
        embedder=embedder,
    )

    async with as_principal(app_conn, TENANT_B, SECRET_LEVEL, USER_B) as tx:
        rows = await tx.fetch("SELECT tenant_id, role_level FROM chunks")

    assert rows
    assert {(r["tenant_id"], r["role_level"]) for r in rows} == {
        (TENANT_B, SECRET_LEVEL)
    }


async def test_ingested_document_is_invisible_to_another_tenant(
    app_conn, clean_db, document, embedder
):
    await ingest_file(app_conn, principal(), path=document, embedder=embedder)

    async with as_principal(app_conn, TENANT_B, SECRET_LEVEL, USER_B) as tx:
        assert await tx.fetch("SELECT id FROM documents") == []
        assert await tx.fetch("SELECT id FROM chunks") == []


async def test_ingested_document_is_invisible_below_its_clearance(
    app_conn, clean_db, document, embedder
):
    await ingest_file(
        app_conn, principal(role_level=SECRET_LEVEL), path=document, embedder=embedder
    )

    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as tx:
        assert await tx.fetch("SELECT id FROM chunks") == []
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as tx:
        assert await tx.fetch("SELECT id FROM chunks")


async def test_embedding_failure_leaves_nothing_behind(
    app_conn, clean_db, document
):
    with pytest.raises(TransientIngestionError):
        await ingest_file(
            app_conn, principal(), path=document, embedder=FailingEmbedder()
        )

    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as tx:
        assert await tx.fetchval("SELECT count(*) FROM documents") == 0
        assert await tx.fetchval("SELECT count(*) FROM chunks") == 0


async def test_vector_count_mismatch_is_rejected_before_writing(
    app_conn, clean_db, document
):
    with pytest.raises(PermanentIngestionError, match="vectors"):
        await ingest_file(
            app_conn, principal(), path=document, embedder=WrongCountEmbedder()
        )

    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as tx:
        assert await tx.fetchval("SELECT count(*) FROM documents") == 0


async def test_reingesting_the_same_content_is_idempotent(
    app_conn, clean_db, document, embedder
):
    """Celery delivers at least once, so this is the redelivery path, not an edge case."""
    first = await ingest_file(app_conn, principal(), path=document, embedder=embedder)
    second = await ingest_file(app_conn, principal(), path=document, embedder=embedder)

    assert second.already_present is True
    assert second.document_id == first.document_id
    assert second.chunk_count == first.chunk_count

    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as tx:
        assert await tx.fetchval("SELECT count(*) FROM documents") == 1
        assert await tx.fetchval("SELECT count(*) FROM chunks") == first.chunk_count


async def test_same_content_in_two_tenants_is_two_documents(
    app_conn, clean_db, document, embedder
):
    """The uniqueness scope is the tenant. Two customers may hold the same file."""
    await ingest_file(app_conn, principal(), path=document, embedder=embedder)
    await ingest_file(
        app_conn,
        principal(tenant_id=TENANT_B, user_id=USER_B),
        path=document,
        embedder=embedder,
    )

    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as tx:
        assert await tx.fetchval("SELECT count(*) FROM documents") == 1
    async with as_principal(app_conn, TENANT_B, PUBLIC_LEVEL, USER_B) as tx:
        assert await tx.fetchval("SELECT count(*) FROM documents") == 1


async def test_content_already_ingested_above_the_callers_clearance_is_reported(
    app_conn, clean_db, document, embedder
):
    await ingest_file(
        app_conn, principal(role_level=SECRET_LEVEL), path=document, embedder=embedder
    )

    with pytest.raises(PermanentIngestionError, match="higher role level"):
        await ingest_file(
            app_conn,
            principal(role_level=PUBLIC_LEVEL),
            path=document,
            embedder=embedder,
        )


async def test_unsupported_file_type_is_a_permanent_failure(
    app_conn, clean_db, tmp_path, embedder
):
    path = tmp_path / "diagram.dwg"
    path.write_bytes(b"binary")

    with pytest.raises(PermanentIngestionError, match="cannot extract text"):
        await ingest_file(app_conn, principal(), path=path, embedder=embedder)


async def test_document_with_no_extractable_text_is_a_permanent_failure(
    app_conn, clean_db, tmp_path, embedder
):
    path = tmp_path / "blank.md"
    path.write_text("   \n\n\t\n")

    with pytest.raises(PermanentIngestionError, match="no extractable text"):
        await ingest_file(app_conn, principal(), path=path, embedder=embedder)


async def test_missing_file_is_a_permanent_failure(
    app_conn, clean_db, tmp_path, embedder
):
    with pytest.raises(PermanentIngestionError, match="cannot read"):
        await ingest_file(
            app_conn, principal(), path=tmp_path / "absent.md", embedder=embedder
        )


async def test_job_lifecycle_records_success(app_conn, clean_db, document, embedder):
    caller = principal()
    job_id = await create_job(
        app_conn, caller, title="expense policy", source_uri=str(document)
    )

    pending = await get_job(app_conn, caller, job_id)
    assert pending["status"] == "pending"
    assert pending["attempts"] == 0

    result = await run_job(app_conn, caller, job_id, document, embedder)

    done = await get_job(app_conn, caller, job_id)
    assert done["status"] == "succeeded"
    assert done["document_id"] == result.document_id
    assert done["chunk_count"] == result.chunk_count
    assert done["attempts"] == 1
    assert done["error"] is None


async def test_job_records_failure_with_a_reason(app_conn, clean_db, document):
    caller = principal()
    job_id = await create_job(
        app_conn, caller, title="expense policy", source_uri=str(document)
    )

    with pytest.raises(TransientIngestionError):
        await run_job(app_conn, caller, job_id, document, FailingEmbedder())

    failed = await get_job(app_conn, caller, job_id)
    assert failed["status"] == "failed"
    assert "rate limited" in failed["error"]
    assert failed["document_id"] is None


async def test_retrying_a_failed_job_succeeds_and_counts_attempts(
    app_conn, clean_db, document, embedder
):
    caller = principal()
    job_id = await create_job(
        app_conn, caller, title="expense policy", source_uri=str(document)
    )

    with pytest.raises(TransientIngestionError):
        await run_job(app_conn, caller, job_id, document, FailingEmbedder())
    await run_job(app_conn, caller, job_id, document, embedder)

    job = await get_job(app_conn, caller, job_id)
    assert job["status"] == "succeeded"
    assert job["attempts"] == 2
    assert job["error"] is None


async def test_document_metadata_comes_from_the_job_not_the_spooled_path(
    app_conn, clean_db, tmp_path, embedder
):
    """The API spools an upload to a file named after the job id, so a document titled
    from its path would be labelled with a UUID and cite as one."""
    caller = principal()
    job_id = await create_job(
        app_conn, caller, title="Employee Handbook", source_uri="handbook.md"
    )
    spooled = tmp_path / f"{job_id}.md"
    spooled.write_text(DOCUMENT)

    await run_job(app_conn, caller, job_id, spooled, embedder)

    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as tx:
        row = await tx.fetchrow("SELECT title, source_uri FROM documents")

    assert row["title"] == "Employee Handbook"
    assert row["source_uri"] == "handbook.md"
    assert str(job_id) not in row["title"]


async def test_rerunning_a_succeeded_job_is_a_no_op(
    app_conn, clean_db, document, embedder
):
    caller = principal()
    job_id = await create_job(
        app_conn, caller, title="expense policy", source_uri=str(document)
    )
    first = await run_job(app_conn, caller, job_id, document, embedder)
    again = await run_job(app_conn, caller, job_id, document, embedder)

    assert again.already_present is True
    assert again.document_id == first.document_id

    job = await get_job(app_conn, caller, job_id)
    assert job["status"] == "succeeded"
    assert job["attempts"] == 1, "a redelivery should not be counted as a new attempt"


async def test_job_from_another_tenant_cannot_be_claimed(
    app_conn, clean_db, document, embedder
):
    """A task message naming the wrong tenant finds no job, because RLS hides it."""
    owner = principal()
    job_id = await create_job(
        app_conn, owner, title="expense policy", source_uri=str(document)
    )

    impostor = Principal(user_id=USER_B, tenant_id=TENANT_B, role_level=SECRET_LEVEL)
    with pytest.raises(PermanentIngestionError, match="not visible"):
        await run_job(app_conn, impostor, job_id, document, embedder)

    assert (await get_job(app_conn, owner, job_id))["status"] == "pending"


async def test_job_is_invisible_below_its_clearance(app_conn, clean_db, document):
    caller = principal(role_level=SECRET_LEVEL)
    job_id = await create_job(
        app_conn, caller, title="classified", source_uri=str(document)
    )

    assert await get_job(app_conn, principal(role_level=PUBLIC_LEVEL), job_id) is None
    assert await get_job(app_conn, caller, job_id) is not None
