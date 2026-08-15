"""Submit a document for ingestion.

Stands in for the upload endpoint until Phase 3 exists. `--sync` runs the pipeline inline,
which is the fastest way to see a document land without a worker running.

    python scripts/ingest.py notes.md \
        --tenant aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa \
        --user   11111111-1111-4111-8111-111111111111 \
        --role-level 1 --sync
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import Principal, connect  # noqa: E402
from app.embeddings import get_embedder  # noqa: E402
from app.ingestion.jobs import create_job, run_job  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Queue a document for ingestion")
    parser.add_argument("path", type=Path)
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--user", required=True, type=UUID)
    parser.add_argument("--role-level", required=True, type=int)
    parser.add_argument("--title")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="run inline instead of enqueuing; no broker or worker needed",
    )
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if not args.path.is_file():
        print(f"no such file: {args.path}", file=sys.stderr)
        return 1

    principal = Principal(
        user_id=args.user, tenant_id=args.tenant, role_level=args.role_level
    )

    conn = await connect()
    try:
        job_id = await create_job(
            conn,
            principal,
            title=args.title or args.path.stem,
            source_uri=str(args.path.resolve()),
        )
        print(f"job {job_id} created")

        if args.sync:
            result = await run_job(
                conn, principal, job_id, args.path, get_embedder()
            )
            print(
                f"document {result.document_id}: {result.chunk_count} chunks"
                + (" (already present)" if result.already_present else "")
            )
            return 0
    finally:
        await conn.close()

    from app.ingestion.tasks import ingest_document

    ingest_document.delay(
        job_id=str(job_id),
        path=str(args.path.resolve()),
        tenant_id=str(principal.tenant_id),
        role_level=principal.role_level,
        user_id=str(principal.user_id),
    )
    print("queued; poll ingestion_jobs for status")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
