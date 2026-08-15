"""Deleting a document.

The property that matters is not that deletion works — it is that deletion cannot reach across
a tenant boundary or above the caller's clearance, and that nothing derived from the document
survives it. An orphaned chunk still carries the text and the embedding, so a half-deletion is
a disclosure, not an inconvenience.
"""

from __future__ import annotations

import uuid

from app.documents import delete_document, list_documents
from conftest import (
    PUBLIC_LEVEL,
    SECRET_LEVEL,
    TENANT_A,
    TENANT_B,
    USER_A,
    USER_B,
    principal,
)


async def chunk_count(conn, document_id) -> int:
    return await conn.fetchval(
        "SELECT count(*) FROM chunks WHERE document_id = $1", document_id
    )


async def test_deleting_a_document_removes_its_chunks_and_embeddings(
    app_conn, seeded, owner_conn
):
    document_id = seeded["a_public_doc"]
    assert await chunk_count(owner_conn, document_id) == 1

    removed = await delete_document(
        app_conn, principal(TENANT_A, PUBLIC_LEVEL), document_id
    )

    assert removed is True
    assert await chunk_count(owner_conn, document_id) == 0
    assert await owner_conn.fetchval(
        "SELECT count(*) FROM documents WHERE id = $1", document_id
    ) == 0


async def test_deletion_leaves_no_orphaned_chunks_anywhere(app_conn, seeded, owner_conn):
    await delete_document(app_conn, principal(TENANT_A, PUBLIC_LEVEL), seeded["a_public_doc"])

    orphans = await owner_conn.fetchval(
        """
        SELECT count(*) FROM chunks c
        LEFT JOIN documents d ON d.id = c.document_id
        WHERE d.id IS NULL
        """
    )
    assert orphans == 0


async def test_another_tenant_cannot_delete_the_document(app_conn, seeded, owner_conn):
    """Tenant B is not refused so much as unable to see the row at all."""
    target = seeded["a_public_doc"]

    removed = await delete_document(
        app_conn, principal(TENANT_B, SECRET_LEVEL, USER_B), target
    )

    assert removed is False
    assert await owner_conn.fetchval(
        "SELECT count(*) FROM documents WHERE id = $1", target
    ) == 1
    assert await chunk_count(owner_conn, target) == 1


async def test_lower_clearance_cannot_delete_a_privileged_document(
    app_conn, seeded, owner_conn
):
    target = seeded["a_secret_doc"]

    removed = await delete_document(
        app_conn, principal(TENANT_A, PUBLIC_LEVEL, USER_A), target
    )

    assert removed is False
    assert await owner_conn.fetchval(
        "SELECT count(*) FROM documents WHERE id = $1", target
    ) == 1


async def test_deleting_something_that_never_existed_reports_absence(app_conn, seeded):
    removed = await delete_document(
        app_conn, principal(TENANT_A, SECRET_LEVEL), uuid.uuid4()
    )
    assert removed is False


async def test_an_unbound_principal_deletes_nothing(app_conn, seeded, owner_conn):
    """Fail closed: with no principal bound, RLS makes every row invisible."""
    target = seeded["a_public_doc"]

    async with app_conn.transaction():
        deleted = await app_conn.fetchval(
            "DELETE FROM documents WHERE id = $1 RETURNING id", target
        )

    assert deleted is None
    assert await owner_conn.fetchval(
        "SELECT count(*) FROM documents WHERE id = $1", target
    ) == 1


async def test_deletion_removes_the_spooled_upload(app_conn, seeded, owner_conn, tmp_path):
    """A user who deletes a document should not leave their original file on the server."""
    document_id = seeded["a_public_doc"]
    job_id = await owner_conn.fetchval(
        """
        INSERT INTO ingestion_jobs (tenant_id, role_level, requested_by, title,
                                    source_uri, status, document_id)
        VALUES ($1, $2, $3, 'a_public report', 'report.pdf', 'succeeded', $4)
        RETURNING id
        """,
        TENANT_A, PUBLIC_LEVEL, USER_A, document_id,
    )
    spooled = tmp_path / f"{job_id}.pdf"
    spooled.write_bytes(b"%PDF-1.4 pretend")
    unrelated = tmp_path / f"{uuid.uuid4()}.pdf"
    unrelated.write_bytes(b"%PDF-1.4 someone else")

    removed = await delete_document(
        app_conn,
        principal(TENANT_A, PUBLIC_LEVEL),
        document_id,
        upload_dir=str(tmp_path),
    )

    assert removed is True
    assert not spooled.exists(), "the spooled upload should be gone"
    assert unrelated.exists(), "and only that document's spool should be touched"


async def test_a_failed_delete_leaves_the_spooled_upload_alone(
    app_conn, seeded, tmp_path, owner_conn
):
    target = seeded["a_secret_doc"]
    job_id = await owner_conn.fetchval(
        """
        INSERT INTO ingestion_jobs (tenant_id, role_level, requested_by, title,
                                    source_uri, status, document_id)
        VALUES ($1, $2, $3, 'a_secret report', 'secret.pdf', 'succeeded', $4)
        RETURNING id
        """,
        TENANT_A, SECRET_LEVEL, USER_A, target,
    )
    spooled = tmp_path / f"{job_id}.pdf"
    spooled.write_bytes(b"%PDF-1.4 privileged")

    removed = await delete_document(
        app_conn,
        principal(TENANT_A, PUBLIC_LEVEL),
        target,
        upload_dir=str(tmp_path),
    )

    assert removed is False
    assert spooled.exists(), "a refused delete must not touch the file"


async def test_listing_shows_only_what_the_principal_may_see(app_conn, seeded):
    at_clearance = await list_documents(app_conn, principal(TENANT_A, SECRET_LEVEL))
    titles = {row["title"] for row in at_clearance}
    assert titles == {"a_public report", "a_secret report"}

    lower = await list_documents(app_conn, principal(TENANT_A, PUBLIC_LEVEL))
    assert {row["title"] for row in lower} == {"a_public report"}

    other_tenant = await list_documents(app_conn, principal(TENANT_B, SECRET_LEVEL, USER_B))
    assert {row["title"] for row in other_tenant} == {"b_public report"}


async def test_listing_reports_chunk_counts(app_conn, seeded):
    rows = await list_documents(app_conn, principal(TENANT_A, PUBLIC_LEVEL))
    assert [row["chunk_count"] for row in rows] == [1]
