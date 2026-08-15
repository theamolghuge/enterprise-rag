"""The dev token endpoint must stay shut by default, and CORS must never be a wildcard.

`app.config` skips .env under pytest, so "default" here means a genuinely empty environment
rather than whatever a developer happens to have configured locally.
"""

from __future__ import annotations

import uuid

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.main import create_app
from app.api.security import verify_token
from app.config import get_settings

TENANT = str(uuid.uuid4())
USER = str(uuid.uuid4())


async def client_for(app) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    )


@pytest_asyncio.fixture
async def app_with(monkeypatch):
    """Builds an app with a given environment, without a lifespan: these routes touch no
    database or Redis."""

    async def build(**env: str):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        return create_app()

    yield build
    get_settings.cache_clear()


async def test_dev_token_endpoint_is_absent_by_default(app_with):
    app = await app_with()
    async with await client_for(app) as client:
        response = await client.post(
            "/v1/dev/token",
            json={"tenant_id": TENANT, "user_id": USER, "role_level": 9},
        )
    assert response.status_code == 404


async def test_dev_token_endpoint_mints_a_usable_token_when_enabled(app_with):
    app = await app_with(ENABLE_DEV_TOKEN_ENDPOINT="true")
    async with await client_for(app) as client:
        response = await client.post(
            "/v1/dev/token",
            json={"tenant_id": TENANT, "user_id": USER, "role_level": 4},
        )

    assert response.status_code == 200
    body = response.json()

    auth = verify_token(body["token"])
    assert str(auth.principal.tenant_id) == TENANT
    assert auth.principal.role_level == 4
    assert "search" in auth.scopes


async def test_dev_token_rejects_an_out_of_range_clearance(app_with):
    app = await app_with(ENABLE_DEV_TOKEN_ENDPOINT="true")
    async with await client_for(app) as client:
        response = await client.post(
            "/v1/dev/token",
            json={"tenant_id": TENANT, "user_id": USER, "role_level": -1},
        )
    assert response.status_code == 422


async def test_cors_allows_the_configured_origin(app_with):
    app = await app_with(CORS_ORIGINS="http://localhost:3000")
    async with await client_for(app) as client:
        response = await client.options(
            "/v1/search",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


async def test_cors_preflight_allows_every_method_the_api_serves(app_with):
    """A method missing from allow_methods fails preflight, and the browser reports only
    'TypeError: Failed to fetch' — no status, no hint that CORS was the cause. Assert each
    one the UI issues, so adding a route with a new verb cannot break the client silently."""
    app = await app_with(CORS_ORIGINS="http://localhost:3000")
    async with await client_for(app) as client:
        for method, path in [
            ("POST", "/v1/search"),
            ("POST", "/v1/documents"),
            ("GET", "/v1/documents"),
            ("DELETE", "/v1/documents/f0000000-0000-4000-8000-000000000001"),
            ("POST", "/v1/chat/stream"),
        ]:
            response = await client.options(
                path,
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": method,
                    "Access-Control-Request-Headers": "authorization,content-type",
                },
            )
            allowed = response.headers.get("access-control-allow-methods", "")
            assert response.status_code == 200, f"preflight refused {method} {path}"
            assert method in allowed, f"{method} missing from '{allowed}' for {path}"


async def test_cors_refuses_an_unlisted_origin(app_with):
    """A wildcard would let any page spend a signed-in user's bearer token."""
    app = await app_with(CORS_ORIGINS="http://localhost:3000")
    async with await client_for(app) as client:
        response = await client.options(
            "/v1/search",
            headers={
                "Origin": "http://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )

    assert response.headers.get("access-control-allow-origin") != "*"
    assert response.headers.get("access-control-allow-origin") != "http://evil.example"
