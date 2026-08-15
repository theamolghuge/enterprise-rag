"""Token verification and the principal it yields.

The token is the only source of tenant and clearance. Nothing in a request body, query
string, or header may influence them: a client that could name its own `tenant_id` would
make Row-Level Security pointless, since RLS trusts whatever the API binds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt

from app.config import get_settings
from app.db import Principal

REQUIRED_CLAIMS = ("sub", "tenant_id", "role_level", "exp")


class TokenError(Exception):
    """The token is missing, malformed, expired, or makes an unusable claim."""


@dataclass(frozen=True)
class AuthContext:
    principal: Principal
    scopes: frozenset[str]

    def has_scopes(self, required: tuple[str, ...]) -> bool:
        return set(required).issubset(self.scopes)


def verify_token(token: str) -> AuthContext:
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            # Pinned explicitly. Accepting the algorithm named in the token's own header is
            # the classic JWT forgery route, and "none" must never be reachable.
            algorithms=[settings.jwt_algorithm],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": list(REQUIRED_CLAIMS)},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError(f"invalid token: {exc}") from exc

    return AuthContext(
        principal=_principal_from_claims(claims),
        scopes=frozenset(_scopes_from_claims(claims)),
    )


def _principal_from_claims(claims: dict) -> Principal:
    try:
        user_id = UUID(str(claims["sub"]))
        tenant_id = UUID(str(claims["tenant_id"]))
    except (ValueError, TypeError) as exc:
        raise TokenError("sub and tenant_id must be UUIDs") from exc

    role_level = claims["role_level"]
    # A string, a float, or a bool here would either raise inside the RLS binding or,
    # worse, coerce into an unintended clearance. Refuse anything but a plain integer.
    if isinstance(role_level, bool) or not isinstance(role_level, int):
        raise TokenError("role_level must be an integer")
    if role_level < 0:
        raise TokenError("role_level must not be negative")

    return Principal(user_id=user_id, tenant_id=tenant_id, role_level=role_level)


def _scopes_from_claims(claims: dict) -> list[str]:
    scope = claims.get("scope")
    if isinstance(scope, str):
        return scope.split()
    scopes = claims.get("scopes", [])
    if isinstance(scopes, list) and all(isinstance(s, str) for s in scopes):
        return scopes
    raise TokenError("scopes must be a space-delimited string or a list of strings")


def issue_token(
    principal: Principal,
    scopes: tuple[str, ...] = (),
    expires_in: timedelta = timedelta(hours=1),
) -> str:
    """Mint a token. A real deployment gets these from its identity provider; this exists
    for local development and tests."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(principal.user_id),
            "tenant_id": str(principal.tenant_id),
            "role_level": principal.role_level,
            "scope": " ".join(scopes),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "iat": now,
            "exp": now + expires_in,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
