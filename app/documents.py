"""Listing and deleting documents.

Both go through `principal_transaction`, so Row-Level Security decides what is visible and
what is deletable. Neither query carries a tenant or role predicate: the policy in
db/migrations/0004 is `FOR ALL`, so its `USING` clause already governs DELETE. A document in
another tenant, or above the caller's clearance, is not merely refused — it is invisible, so
the delete matches nothing and reports the same "not found" as an id that never existed.

Deletion also removes the spooled upload. Leaving it would mean a user who deletes a document
still has their original PDF sitting on the server, which is not what "delete" means to them.
"""

from __future__ import annotations

import logging
from pathlib import Path
from uuid import UUID

import asyncpg

from app.db import Principal, principal_transaction

logger = logging.getLogger(__name__)

LIST_DOCUMENTS_SQL = """
SELECT d.id, d.title, d.role_level, d.source_uri, d.created_at,
       count(c.id) AS chunk_count
FROM documents d
LEFT JOIN chunks c ON c.document_id = d.id
GROUP BY d.id, d.title, d.role_level, d.source_uri, d.created_at
ORDER BY d.created_at DESC
LIMIT $1
"""


async def list_documents(
    conn: asyncpg.Connection, principal: Principal, *, limit: int = 100
) -> list[asyncpg.Record]:
    async with principal_transaction(conn, principal) as tx:
        return await tx.fetch(LIST_DOCUMENTS_SQL, limit)


async def delete_document(
    conn: asyncpg.Connection,
    principal: Principal,
    document_id: UUID,
    *,
    upload_dir: str | None = None,
) -> bool:
    """Delete one document and everything derived from it.

    Returns False when the document does not exist for this principal, which the caller
    should report as 404 rather than 403 so ids cannot be probed across tenants.

    Chunks and their embeddings go with it: `chunks.document_id` is `ON DELETE CASCADE`.
    Cascades are referential-integrity actions, so they are not themselves filtered by RLS —
    but they can only ever fire for a row the policy already allowed us to delete.
    """
    async with principal_transaction(conn, principal) as tx:
        # Read the job ids before the delete, because ingestion_jobs.document_id is
        # ON DELETE SET NULL and the link to the spooled file disappears with it.
        job_ids = [
            row["id"]
            for row in await tx.fetch(
                "SELECT id FROM ingestion_jobs WHERE document_id = $1", document_id
            )
        ]
        deleted = await tx.fetchval(
            "DELETE FROM documents WHERE id = $1 RETURNING id", document_id
        )

    if deleted is None:
        return False

    if upload_dir:
        _remove_spooled_files(upload_dir, job_ids)
    return True


def _remove_spooled_files(upload_dir: str, job_ids: list[UUID]) -> None:
    """Remove uploads spooled under these job ids.

    The path is rebuilt from the upload directory and a UUID rather than taken from the
    database, so no stored value can ever steer this at a file outside the spool.
    """
    directory = Path(upload_dir)
    for job_id in job_ids:
        for spooled in directory.glob(f"{job_id}.*"):
            try:
                spooled.unlink()
            except OSError:
                # The document is already gone from the database; a stranded temp file is
                # not worth failing the request over.
                logger.warning("could not remove spooled upload %s", spooled)
