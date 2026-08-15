"""Apply SQL migrations in db/migrations in filename order, once each.

Connects as the owner/superuser (DATABASE_URL) because extensions and role creation
require it. Applied filenames are recorded in schema_migrations.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import asyncpg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"
DEFAULT_DSN = "postgresql://postgres:postgres@localhost:5433/rag"


async def main() -> int:
    dsn = os.environ.get("DATABASE_URL", DEFAULT_DSN)
    app_password = os.environ.get("APP_DB_PASSWORD", "rag_app_dev")

    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename   text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        applied = {
            r["filename"]
            for r in await conn.fetch("SELECT filename FROM schema_migrations")
        }

        pending = sorted(
            p for p in MIGRATIONS_DIR.glob("*.sql") if p.name not in applied
        )
        if not pending:
            print("no pending migrations")

        for path in pending:
            print(f"applying {path.name} ... ", end="", flush=True)
            async with conn.transaction():
                await conn.execute(path.read_text())
                await conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES ($1)", path.name
                )
            print("ok")

        # Kept out of the SQL files so no password is ever committed.
        await conn.execute(f"ALTER ROLE rag_app PASSWORD {quote_literal(app_password)}")
        print("rag_app password set from APP_DB_PASSWORD")

        await report(conn)
    finally:
        await conn.close()
    return 0


def quote_literal(value: str) -> str:
    """ALTER ROLE ... PASSWORD does not accept bind parameters."""
    return "'" + value.replace("'", "''") + "'"


async def report(conn: asyncpg.Connection) -> None:
    rows = await conn.fetch(
        """
        SELECT c.relname AS table_name, c.relrowsecurity AS rls_enabled,
               c.relforcerowsecurity AS rls_forced,
               count(p.polname) AS policies
        FROM pg_class c
        LEFT JOIN pg_policy p ON p.polrelid = c.oid
        WHERE c.relname IN ('documents', 'chunks')
        GROUP BY 1, 2, 3
        ORDER BY 1
        """
    )
    for r in rows:
        print(
            f"  {r['table_name']}: rls={r['rls_enabled']} forced={r['rls_forced']} "
            f"policies={r['policies']}"
        )

    guard = await conn.fetchrow(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'rag_app'"
    )
    print(f"  rag_app: superuser={guard['rolsuper']} bypassrls={guard['rolbypassrls']}")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
