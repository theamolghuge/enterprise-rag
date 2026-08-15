"""Database access and the one mechanism that makes Row-Level Security work.

Every query against documents, chunks, or ingestion_jobs must run inside
`principal_transaction`. Nothing else binds the principal, and an unbound connection sees
no rows at all -- see tests/test_rls_isolation.py.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, Sequence
from uuid import UUID

import asyncpg

from app.config import get_settings

Vector = Sequence[float]


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. In Phase 3 this comes from a verified JWT; ingestion
    workers carry the uploader's principal so writes are checked against their clearance
    rather than performed with ambient authority."""

    user_id: UUID
    tenant_id: UUID
    role_level: int


async def register_vector_codec(conn: asyncpg.Connection) -> None:
    """Teach asyncpg the pgvector wire format so queries pass and receive plain lists of
    floats instead of hand-built literals and ::vector casts."""
    await conn.set_type_codec(
        "vector",
        schema="public",
        format="text",
        encoder=_encode_vector,
        decoder=_decode_vector,
    )


def _encode_vector(value: Vector) -> str:
    return "[" + ",".join(repr(float(v)) for v in value) + "]"


def _decode_vector(value: str) -> list[float]:
    inner = value.strip()[1:-1]
    if not inner:
        return []
    return [float(part) for part in inner.split(",")]


async def create_pool(dsn: str | None = None, **kwargs) -> asyncpg.Pool:
    settings = get_settings()
    return await asyncpg.create_pool(
        dsn or settings.app_database_url,
        init=register_vector_codec,
        **kwargs,
    )


async def connect(dsn: str | None = None) -> asyncpg.Connection:
    settings = get_settings()
    conn = await asyncpg.connect(dsn or settings.app_database_url)
    await register_vector_codec(conn)
    return conn


@asynccontextmanager
async def principal_transaction(
    conn: asyncpg.Connection, principal: Principal
) -> AsyncIterator[asyncpg.Connection]:
    """Open a transaction with the principal bound to it.

    `set_config(..., is_local => true)` scopes the settings to this transaction, so the
    identity cannot leak to whichever request borrows this pooled connection next.
    """
    async with conn.transaction():
        await conn.execute(
            "SELECT set_config('app.tenant_id', $1, true),"
            "       set_config('app.role_level', $2, true)",
            str(principal.tenant_id),
            str(principal.role_level),
        )
        yield conn
