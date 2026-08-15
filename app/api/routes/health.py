from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from app.api.deps import CurrentConnection

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def liveness() -> dict[str, str]:
    """Is the process up. Deliberately touches no dependency, so a database blip does not
    get the container killed and restarted into the same blip."""
    return {"status": "ok"}


@router.get("/readyz")
async def readiness(conn: CurrentConnection) -> dict[str, str]:
    """Can the process serve traffic: unauthenticated, but it does check the database."""
    try:
        await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"database unavailable: {exc}",
        ) from exc
    return {"status": "ready"}
