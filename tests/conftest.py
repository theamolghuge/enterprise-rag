from __future__ import annotations

import hashlib
import os
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

import asyncpg
import pytest
import pytest_asyncio

from app.config import EMBEDDING_DIM
from app.db import Principal, principal_transaction, register_vector_codec

# The suite runs offline: no embedding provider is ever called.
os.environ.setdefault("EMBEDDING_PROVIDER", "hashing")

# This suite truncates documents, chunks, and ingestion_jobs between tests, so it must never
# point at a database anyone is developing against. It gets its own, created and migrated by
# `make db-test`, and deliberately ignores DATABASE_URL and APP_DATABASE_URL so that a normal
# local configuration cannot aim the truncation at real data.
TEST_DB = "rag_test"
OWNER_DSN = os.environ.get(
    "TEST_DATABASE_URL", f"postgresql://postgres:postgres@localhost:5433/{TEST_DB}"
)
APP_DSN = os.environ.get(
    "TEST_APP_DATABASE_URL",
    "postgresql://rag_app:{}@localhost:5433/{}".format(
        os.environ.get("APP_DB_PASSWORD", "rag_app_dev"), TEST_DB
    ),
)


def _require_disposable(dsn: str) -> None:
    """Refuse to run against a database whose name does not mark it as disposable.

    A `_test` suffix is trivial to satisfy in CI and is the last line of defence against a
    truncation landing on a development corpus.
    """
    name = dsn.rsplit("/", 1)[-1].split("?")[0]
    if not name.endswith("_test"):
        raise RuntimeError(
            f"refusing to run destructive tests against database '{name}': this suite "
            "truncates tables. Point TEST_DATABASE_URL and TEST_APP_DATABASE_URL at a "
            "database whose name ends in '_test' (see `make db-test`)."
        )


_require_disposable(OWNER_DSN)
_require_disposable(APP_DSN)

# Code that builds its own pool from settings rather than taking a fixture connection — the
# Celery task, the API app — has to land on the test database as well, or it will look for
# rows the suite wrote somewhere else.
os.environ["APP_DATABASE_URL"] = APP_DSN
os.environ["DATABASE_URL"] = OWNER_DSN

TENANT_A = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
TENANT_B = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
USER_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
USER_B = uuid.UUID("22222222-2222-4222-8222-222222222222")

PUBLIC_LEVEL = 1
SECRET_LEVEL = 5

@asynccontextmanager
async def as_principal(
    conn: asyncpg.Connection,
    tenant_id: uuid.UUID | None,
    role_level: int | None,
    user_id: uuid.UUID = USER_A,
) -> AsyncIterator[asyncpg.Connection]:
    """Bind a principal through the same helper the application uses. Passing None for
    both leaves the principal unbound, which is how the fail-closed tests work."""
    if tenant_id is None and role_level is None:
        async with conn.transaction():
            yield conn
        return

    caller = Principal(user_id=user_id, tenant_id=tenant_id, role_level=role_level)
    async with principal_transaction(conn, caller) as tx:
        yield tx


def one_hot(index: int) -> list[float]:
    values = [0.0] * EMBEDDING_DIM
    values[index] = 1.0
    return values


def principal(
    tenant_id: uuid.UUID = TENANT_A,
    role_level: int = PUBLIC_LEVEL,
    user_id: uuid.UUID = USER_A,
) -> Principal:
    return Principal(user_id=user_id, tenant_id=tenant_id, role_level=role_level)


@pytest_asyncio.fixture
async def owner_conn() -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(OWNER_DSN)
    await register_vector_codec(conn)
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def app_conn() -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(APP_DSN)
    await register_vector_codec(conn)
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def clean_db(owner_conn: asyncpg.Connection) -> asyncpg.Connection:
    await owner_conn.execute("TRUNCATE ingestion_jobs, chunks, documents CASCADE")
    return owner_conn


@pytest_asyncio.fixture
async def seeded(clean_db: asyncpg.Connection) -> dict[str, uuid.UUID]:
    """Three documents that only RLS can tell apart at query time: two tenants, and two
    clearance levels within tenant A. All chunks share one embedding and overlapping
    wording, so neither vector nor keyword similarity can be what excludes a row."""
    ids: dict[str, uuid.UUID] = {}
    fixtures = [
        ("a_public", TENANT_A, PUBLIC_LEVEL, USER_A,
         "quarterly revenue was strong across EMEA accounts"),
        ("a_secret", TENANT_A, SECRET_LEVEL, USER_A,
         "quarterly revenue restatement pending external audit"),
        ("b_public", TENANT_B, PUBLIC_LEVEL, USER_B,
         "quarterly revenue was strong across APAC accounts"),
    ]

    for key, tenant, level, user, content in fixtures:
        doc_id = await clean_db.fetchval(
            """
            INSERT INTO documents (tenant_id, role_level, title, uploaded_by,
                                   content_sha256)
            VALUES ($1, $2, $3, $4, $5) RETURNING id
            """,
            tenant, level, f"{key} report", user,
            hashlib.sha256(content.encode()).digest(),
        )
        chunk_id = await clean_db.fetchval(
            """
            INSERT INTO chunks (document_id, tenant_id, role_level, ordinal,
                                content, embedding)
            VALUES ($1, $2, $3, 0, $4, $5) RETURNING id
            """,
            doc_id, tenant, level, content, one_hot(0),
        )
        ids[f"{key}_doc"] = doc_id
        ids[f"{key}_chunk"] = chunk_id

    return ids


@pytest.fixture
def query_embedding() -> list[float]:
    return one_hot(0)
