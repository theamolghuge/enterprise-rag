"""FastAPI application.

Long-lived resources (the connection pool, the Redis client, the embedder) are created once
in the lifespan and stored on `app.state`, so dependencies read them instead of building
them per request. Tests replace them on the same attributes.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app.agent.factory import get_llm_client
from app.agent.llm import PermanentLLMError
from app.api.deps import CeleryDispatcher
from app.api.ratelimit import RateLimiter
from app.api.routes import chat, dev, documents, health, search
from app.config import DEV_JWT_SECRET, get_settings
from app.db import create_pool
from app.embeddings import get_embedder

logger = logging.getLogger(__name__)

API_PREFIX = "/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()

    app.state.pool = await create_pool(min_size=2, max_size=10)
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.rate_limiter = RateLimiter(
        redis=app.state.redis,
        per_user=settings.rate_limit_per_user,
        per_tenant=settings.rate_limit_per_tenant,
        window_seconds=settings.rate_limit_window_seconds,
    )
    app.state.embedder = get_embedder()
    app.state.dispatcher = CeleryDispatcher()

    # The agent is optional. Retrieval and ingestion work without a model, so a missing key
    # disables /v1/chat rather than preventing the service from starting.
    try:
        app.state.llm = get_llm_client()
    except PermanentLLMError as exc:
        app.state.llm = None
        logger.warning("agent disabled: %s", exc)

    if settings.jwt_secret == DEV_JWT_SECRET:
        logger.warning(
            "JWT_SECRET is the built-in development value: any client can mint a token "
            "for any tenant at any role level. Set JWT_SECRET before exposing this API."
        )
    if settings.enable_dev_token_endpoint:
        logger.warning(
            "POST /v1/dev/token is enabled: it mints a token for ANY tenant at ANY role "
            "level without authentication. Never enable this outside local development."
        )
    logger.info("api ready: embeddings via %s", settings.embedding_provider)
    try:
        yield
    finally:
        await app.state.pool.close()
        await app.state.redis.aclose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Enterprise RAG API",
        version="0.3.0",
        summary="Role-aware retrieval over internal company knowledge",
        lifespan=lifespan,
    )
    settings = get_settings()
    app.add_middleware(
        CORSMiddleware,
        # Explicit origins, never "*": the browser sends a bearer token, and a wildcard
        # would let any page on the internet spend a signed-in user's session.
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        # Enumerated rather than "*", and this list has to grow with the API: a method
        # missing here fails the browser's preflight, which surfaces as an opaque
        # "TypeError: Failed to fetch" with no clue that CORS was the cause.
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.include_router(health.router)
    app.include_router(search.router, prefix=API_PREFIX)
    app.include_router(documents.router, prefix=API_PREFIX)
    app.include_router(chat.router, prefix=API_PREFIX)
    app.include_router(dev.router, prefix=API_PREFIX)
    return app


app = create_app()
