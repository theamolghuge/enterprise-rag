"""Mint a development bearer token.

Real deployments get tokens from their identity provider; this exists so you can exercise
the API locally.

    export TOKEN=$(python scripts/mint_token.py \
        --tenant aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa \
        --user   11111111-1111-4111-8111-111111111111 \
        --role-level 1)
    curl -H "Authorization: Bearer $TOKEN" ...

Not named token.py: this directory lands on sys.path, and that name shadows the standard
library's `token` module, which breaks `inspect` and anything importing it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.security import issue_token  # noqa: E402
from app.db import Principal  # noqa: E402

DEFAULT_SCOPES = (
    "search",
    "documents:write",
    "documents:read",
    "documents:delete",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Mint a development JWT")
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--user", required=True, type=UUID)
    parser.add_argument("--role-level", required=True, type=int)
    parser.add_argument(
        "--scopes",
        nargs="*",
        default=list(DEFAULT_SCOPES),
        help=f"default: {' '.join(DEFAULT_SCOPES)}",
    )
    args = parser.parse_args()

    print(
        issue_token(
            Principal(
                user_id=args.user, tenant_id=args.tenant, role_level=args.role_level
            ),
            scopes=tuple(args.scopes),
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
