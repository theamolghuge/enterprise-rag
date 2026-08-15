"""Request dependencies: authentication, authorization, rate limiting, resources.

Order matters. Authenticate first so a rejected token costs nothing, then authorize the
operation, then spend the rate-limit budget. Charging an unauthenticated caller against a
limit would let anyone exhaust a known user's quota.
"""

from __future__ import annotations

from typing import Annotated, AsyncIterator, Protocol
from uuid import UUID

import asyncpg
from fastapi import Depends, HTTPException, Request, status

from app.api.ratelimit import RateLimiter, RateLimitExceeded
from app.api.security import AuthContext, TokenError, verify_token
from app.db import Principal
from app.embeddings import Embedder

UNAUTHENTICATED_HEADERS = {"WWW-Authenticate": "Bearer"}


class TaskDispatcher(Protocol):
    def enqueue_ingestion(
        self, *, job_id: UUID, path: str, principal: Principal
    ) -> None: ...


class CeleryDispatcher:
    def enqueue_ingestion(
        self, *, job_id: UUID, path: str, principal: Principal
    ) -> None:
        from app.ingestion.tasks import ingest_document

        ingest_document.delay(
            job_id=str(job_id),
            path=path,
            tenant_id=str(principal.tenant_id),
            role_level=principal.role_level,
            user_id=str(principal.user_id),
        )


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.pool


def get_embedder_dep(request: Request) -> Embedder:
    return request.app.state.embedder


def get_dispatcher(request: Request) -> TaskDispatcher:
    return request.app.state.dispatcher


def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter


async def get_connection(
    pool: Annotated[asyncpg.Pool, Depends(get_pool)],
) -> AsyncIterator[asyncpg.Connection]:
    """Acquire late and release early: the connection is held only for the handler's
    lifetime, never across an embedding or LLM call made outside it."""
    async with pool.acquire() as conn:
        yield conn


async def get_auth_context(request: Request) -> AuthContext:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing bearer token",
            headers=UNAUTHENTICATED_HEADERS,
        )
    try:
        return verify_token(token.strip())
    except TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers=UNAUTHENTICATED_HEADERS,
        ) from exc


def require_scopes(*required: str):
    """Role-based authorization on the operation. Data-level access is not decided here;
    RLS decides that from the principal bound to the transaction."""

    async def dependency(
        auth: Annotated[AuthContext, Depends(get_auth_context)],
        limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    ) -> AuthContext:
        if not auth.has_scopes(required):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"token is missing required scope(s): {', '.join(required)}",
            )
        try:
            await limiter.check(auth.principal)
        except RateLimitExceeded as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after)},
            ) from exc
        return auth

    return dependency


CurrentConnection = Annotated[asyncpg.Connection, Depends(get_connection)]
CurrentEmbedder = Annotated[Embedder, Depends(get_embedder_dep)]
CurrentDispatcher = Annotated[TaskDispatcher, Depends(get_dispatcher)]
