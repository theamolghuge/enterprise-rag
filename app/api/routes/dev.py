"""Development-only token minting.

This endpoint hands out a token for any tenant at any clearance to whoever asks. That is
useful for local work — switching tenant and role in the UI is the fastest way to see the
isolation model behave — and catastrophic anywhere else.

It is therefore off unless `ENABLE_DEV_TOKEN_ENDPOINT` is explicitly set, answers 404 rather
than 403 when disabled so it does not advertise itself, and makes the API log a warning for
as long as it is on. In production the frontend gets its token from the identity provider and
this route stays dark.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.api.security import issue_token
from app.config import get_settings
from app.db import Principal

router = APIRouter(tags=["dev"])

DEFAULT_SCOPES = (
    "search",
    "documents:write",
    "documents:read",
    "documents:delete",
)


class DevTokenRequest(BaseModel):
    tenant_id: UUID
    user_id: UUID
    role_level: int = Field(ge=0, le=100)
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_SCOPES))


class DevTokenResponse(BaseModel):
    token: str
    tenant_id: UUID
    user_id: UUID
    role_level: int
    scopes: list[str]


@router.post("/dev/token", response_model=DevTokenResponse)
async def mint_dev_token(payload: DevTokenRequest) -> DevTokenResponse:
    if not get_settings().enable_dev_token_endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    principal = Principal(
        user_id=payload.user_id,
        tenant_id=payload.tenant_id,
        role_level=payload.role_level,
    )
    return DevTokenResponse(
        token=issue_token(principal, scopes=tuple(payload.scopes)),
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        role_level=principal.role_level,
        scopes=payload.scopes,
    )
