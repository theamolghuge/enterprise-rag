"""Proof that tenant and role isolation holds in the database.

Every query here is written the way a careless endpoint would write it: no tenant or role
predicate in the SQL at all. If a row from another tenant or above the caller's clearance
comes back, the policies are not doing their job.
"""

from __future__ import annotations

import asyncpg
import pytest

from conftest import (
    PUBLIC_LEVEL,
    SECRET_LEVEL,
    TENANT_A,
    TENANT_B,
    as_principal,
    one_hot,
)

ALL_CHUNKS = "SELECT id, tenant_id, role_level, content FROM chunks"
ALL_DOCUMENTS = "SELECT id, tenant_id, role_level, title FROM documents"


async def test_query_without_filters_sees_only_own_tenant(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as conn:
        rows = await conn.fetch(ALL_CHUNKS)

    assert rows, "tenant A should see its own chunks"
    assert {r["tenant_id"] for r in rows} == {TENANT_A}
    assert seeded["b_public_chunk"] not in {r["id"] for r in rows}


async def test_role_level_ceiling_hides_privileged_chunks(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as conn:
        visible = {r["id"] for r in await conn.fetch(ALL_CHUNKS)}

    assert seeded["a_public_chunk"] in visible
    assert seeded["a_secret_chunk"] not in visible


async def test_higher_clearance_sees_everything_in_its_tenant(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as conn:
        visible = {r["id"] for r in await conn.fetch(ALL_CHUNKS)}

    assert {seeded["a_public_chunk"], seeded["a_secret_chunk"]} <= visible


async def test_documents_are_isolated_too(app_conn, seeded):
    async with as_principal(app_conn, TENANT_B, SECRET_LEVEL) as conn:
        rows = await conn.fetch(ALL_DOCUMENTS)

    assert {r["tenant_id"] for r in rows} == {TENANT_B}


async def test_vector_search_cannot_leak_across_tenants(app_conn, seeded, query_embedding):
    # Every seeded chunk carries the identical embedding, so similarity ranking offers no
    # protection here: whatever comes back was permitted by policy, not by distance.
    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as conn:
        rows = await conn.fetch(
            """
            SELECT id, tenant_id, role_level, 1 - (embedding <=> $1) AS score
            FROM chunks
            ORDER BY embedding <=> $1
            LIMIT 50
            """,
            query_embedding,
        )

    assert len(rows) == 1
    assert rows[0]["id"] == seeded["a_public_chunk"]
    assert rows[0]["score"] == pytest.approx(1.0)


async def test_hybrid_search_cannot_leak_across_tenants(app_conn, seeded, query_embedding):
    hybrid_sql = """
        WITH semantic AS (
            SELECT id, tenant_id, content,
                   row_number() OVER (ORDER BY embedding <=> $1) AS rank
            FROM chunks
            ORDER BY embedding <=> $1
            LIMIT 50
        ),
        keyword AS (
            SELECT id, tenant_id, content,
                   row_number() OVER (ORDER BY word_similarity($2, content) DESC) AS rank
            FROM chunks
            WHERE $2 <% content
            LIMIT 50
        )
        SELECT COALESCE(s.id, k.id) AS id,
               COALESCE(s.tenant_id, k.tenant_id) AS tenant_id,
               COALESCE(1.0 / (60 + s.rank), 0)
             + COALESCE(1.0 / (60 + k.rank), 0) AS fused
        FROM semantic s
        FULL OUTER JOIN keyword k USING (id)
        ORDER BY fused DESC
        LIMIT $3
    """
    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as conn:
        rows = await conn.fetch(hybrid_sql, query_embedding, "quarterly revenue", 10)

    assert [r["id"] for r in rows] == [seeded["a_public_chunk"]]


async def test_unbound_principal_returns_nothing(app_conn, seeded):
    """Fail closed: an endpoint that forgets to bind the principal gets no data, not all
    of it."""
    async with as_principal(app_conn, None, None) as conn:
        assert await conn.fetch(ALL_CHUNKS) == []
        assert await conn.fetch(ALL_DOCUMENTS) == []


async def test_blank_principal_returns_nothing(app_conn, seeded):
    async with app_conn.transaction():
        await app_conn.execute("SELECT set_config('app.tenant_id', '', true)")
        await app_conn.execute("SELECT set_config('app.role_level', '', true)")
        assert await app_conn.fetch(ALL_CHUNKS) == []


async def test_principal_does_not_leak_to_next_transaction(app_conn, seeded):
    """set_config(..., is_local => true) is what keeps a pooled connection from carrying
    one request's identity into the next."""
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as conn:
        assert await conn.fetch(ALL_CHUNKS)

    async with app_conn.transaction():
        assert await app_conn.fetch(ALL_CHUNKS) == []


async def test_cannot_insert_into_another_tenant(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as conn:
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute(
                """
                INSERT INTO documents (tenant_id, role_level, title, uploaded_by)
                VALUES ($1, $2, 'smuggled', $3)
                """,
                TENANT_B, PUBLIC_LEVEL, seeded["b_public_doc"],
            )


async def test_cannot_insert_above_own_clearance(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as conn:
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute(
                """
                INSERT INTO documents (tenant_id, role_level, title, uploaded_by)
                VALUES ($1, $2, 'over-classified', $3)
                """,
                TENANT_A, SECRET_LEVEL, seeded["a_public_doc"],
            )


async def test_permitted_insert_succeeds(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as conn:
        doc_id = await conn.fetchval(
            """
            INSERT INTO documents (tenant_id, role_level, title, uploaded_by)
            VALUES ($1, $2, 'own tenant report', $3) RETURNING id
            """,
            TENANT_A, SECRET_LEVEL, seeded["a_public_doc"],
        )
        chunk_id = await conn.fetchval(
            """
            INSERT INTO chunks (document_id, tenant_id, role_level, ordinal,
                                content, embedding)
            VALUES ($1, $2, $3, 0, 'new content', $4) RETURNING id
            """,
            doc_id, TENANT_A, SECRET_LEVEL, one_hot(7),
        )
    assert chunk_id is not None


async def test_cannot_move_a_row_into_another_tenant(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, SECRET_LEVEL) as conn:
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute(
                "UPDATE documents SET tenant_id = $1 WHERE id = $2",
                TENANT_B, seeded["a_public_doc"],
            )


async def test_update_and_delete_cannot_touch_invisible_rows(app_conn, seeded):
    async with as_principal(app_conn, TENANT_A, PUBLIC_LEVEL) as conn:
        updated = await conn.execute(
            "UPDATE chunks SET content = 'tampered' WHERE id = $1",
            seeded["a_secret_chunk"],
        )
        deleted = await conn.execute(
            "DELETE FROM chunks WHERE id = $1", seeded["b_public_chunk"]
        )

    assert updated == "UPDATE 0"
    assert deleted == "DELETE 0"


async def test_app_role_cannot_bypass_rls(owner_conn):
    """The guard rail behind every test above: an owner or superuser or BYPASSRLS role
    would ignore policies entirely, so the pool must authenticate as none of those."""
    role = await owner_conn.fetchrow(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'rag_app'"
    )
    assert role is not None, "rag_app role is missing"
    assert role["rolsuper"] is False
    assert role["rolbypassrls"] is False

    owners = await owner_conn.fetch(
        """
        SELECT c.relname, pg_get_userbyid(c.relowner) AS owner
        FROM pg_class c
        WHERE c.relname IN ('documents', 'chunks')
        """
    )
    assert {r["owner"] for r in owners} == {"postgres"}
    assert "rag_app" not in {r["owner"] for r in owners}


async def test_rls_is_enabled_and_forced(owner_conn):
    rows = await owner_conn.fetch(
        """
        SELECT relname, relrowsecurity, relforcerowsecurity
        FROM pg_class WHERE relname IN ('documents', 'chunks')
        """
    )
    assert len(rows) == 2
    for r in rows:
        assert r["relrowsecurity"], f"RLS disabled on {r['relname']}"
        assert r["relforcerowsecurity"], f"RLS not forced on {r['relname']}"
