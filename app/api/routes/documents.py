"""Upload and job status.

Upload does no parsing or embedding: it spools the file, records a job, enqueues the
Phase 2 task, and returns 202. Ingesting inline would block the event loop for minutes and
time the client out.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)

from app.api.deps import CurrentConnection, CurrentDispatcher, require_scopes
from app.api.schemas import (
    DocumentList,
    DocumentSummary,
    IngestionAccepted,
    JobStatus,
)
from app.api.security import AuthContext
from app.config import get_settings
from app.documents import delete_document, list_documents
from app.ingestion.jobs import create_job, get_job
from app.parsers import PLAIN_SUFFIXES

router = APIRouter(tags=["documents"])

ALLOWED_SUFFIXES = PLAIN_SUFFIXES | {".pdf", ".docx"}
COPY_CHUNK_BYTES = 1024 * 1024


@router.post(
    "/documents",
    response_model=IngestionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    auth: Annotated[AuthContext, Depends(require_scopes("documents:write"))],
    conn: CurrentConnection,
    dispatcher: CurrentDispatcher,
    file: Annotated[UploadFile, File()],
    title: Annotated[str | None, Form()] = None,
) -> IngestionAccepted:
    settings = get_settings()
    filename = Path(file.filename or "upload")
    suffix = filename.suffix.lower()

    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"unsupported file type '{suffix}'; "
            f"allowed: {', '.join(sorted(ALLOWED_SUFFIXES))}",
        )

    document_title = title or filename.stem
    job_id = await create_job(
        conn, auth.principal, title=document_title, source_uri=filename.name
    )

    spool_dir = Path(settings.upload_dir)
    spool_dir.mkdir(parents=True, exist_ok=True)
    # The job id names the file, so two uploads of the same filename cannot collide and a
    # spooled file is always traceable back to its job.
    spooled = spool_dir / f"{job_id}{suffix}"

    try:
        await _spool(file, spooled, settings.max_upload_bytes)
    except _UploadTooLarge:
        spooled.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"upload exceeds {settings.max_upload_bytes} bytes",
        ) from None

    dispatcher.enqueue_ingestion(
        job_id=job_id, path=str(spooled.resolve()), principal=auth.principal
    )
    return IngestionAccepted(job_id=job_id, status="pending", title=document_title)


@router.get("/documents", response_model=DocumentList)
async def list_documents_route(
    auth: Annotated[AuthContext, Depends(require_scopes("documents:read"))],
    conn: CurrentConnection,
) -> DocumentList:
    """Documents this principal can see. RLS does the filtering, not this query."""
    rows = await list_documents(conn, auth.principal)
    return DocumentList(
        count=len(rows),
        documents=[
            DocumentSummary(
                id=row["id"],
                title=row["title"],
                role_level=row["role_level"],
                source_uri=row["source_uri"],
                chunk_count=row["chunk_count"],
                created_at=row["created_at"],
            )
            for row in rows
        ],
    )


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document_route(
    document_id: UUID,
    auth: Annotated[AuthContext, Depends(require_scopes("documents:delete"))],
    conn: CurrentConnection,
) -> None:
    """Delete a document, its chunks and embeddings, and its spooled upload.

    Requires `documents:delete` rather than `documents:write`, so a token minted to feed the
    corpus cannot also erase it.
    """
    removed = await delete_document(
        conn,
        auth.principal,
        document_id,
        upload_dir=get_settings().upload_dir,
    )
    if not removed:
        # Invisible to this principal, whether it belongs to another tenant, sits above the
        # caller's clearance, or never existed. All three answer alike so ids stay unprobeable.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="document not found"
        )


@router.get("/documents/jobs/{job_id}", response_model=JobStatus)
async def read_job(
    job_id: UUID,
    auth: Annotated[AuthContext, Depends(require_scopes("documents:read"))],
    conn: CurrentConnection,
) -> JobStatus:
    row = await get_job(conn, auth.principal, job_id)
    if row is None:
        # A job in another tenant is hidden by RLS and reported as absent rather than
        # forbidden, so job ids cannot be probed across tenants.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found"
        )
    return JobStatus(
        job_id=row["id"],
        status=row["status"],
        title=row["title"],
        source_uri=row["source_uri"],
        attempts=row["attempts"],
        chunk_count=row["chunk_count"],
        document_id=row["document_id"],
        error=row["error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class _UploadTooLarge(Exception):
    pass


async def _spool(file: UploadFile, destination: Path, max_bytes: int) -> None:
    """Stream to disk with a hard cap, so a large upload cannot exhaust memory."""
    written = 0
    with destination.open("wb") as sink:
        while data := await file.read(COPY_CHUNK_BYTES):
            written += len(data)
            if written > max_bytes:
                raise _UploadTooLarge
            sink.write(data)
