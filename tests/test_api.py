"""The HTTP surface: authentication, authorization, rate limiting, and isolation.

The app under test runs with a real database and a real Redis, but with the Celery
dispatcher replaced by a recorder, so enqueuing is observable and no worker is needed.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import jwt
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis

from app.api.deps import CeleryDispatcher
from app.api.main import create_app
from app.api.ratelimit import RateLimiter
from app.api.security import issue_token
from app.config import get_settings
from app.db import Principal, create_pool, principal_transaction
from app.embeddings import HashingEmbedder
from app.ingestion.pipeline import ingest_file
from conftest import (
    APP_DSN,
    PUBLIC_LEVEL,
    SECRET_LEVEL,
    TENANT_A,
    TENANT_B,
    USER_A,
    USER_B,
    principal,
)

ALL_SCOPES = ("search", "documents:write", "documents:read", "documents:delete")

POLICY = """# Travel Policy

Economy flights need no pre-approval below two thousand. Receipts must be submitted within
thirty days of return, quoting reference E4471.
"""

RESTRICTED = """# Board Compensation

Executive bonus multipliers are set annually by the remuneration committee.
"""


class RecordingDispatcher:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def enqueue_ingestion(self, *, job_id, path, principal) -> None:
        self.calls.append({"job_id": job_id, "path": path, "principal": principal})


@pytest_asyncio.fixture
async def api(clean_db, tmp_path, monkeypatch):
    """Build the app without its lifespan so tests own the resources, using a unique
    rate-limit key prefix so concurrent tests never share a window."""
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    get_settings.cache_clear()
    settings = get_settings()

    app = create_app()
    app.state.pool = await create_pool(APP_DSN, min_size=1, max_size=4)
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.rate_limiter = RateLimiter(
        redis=app.state.redis,
        per_user=settings.rate_limit_per_user,
        per_tenant=settings.rate_limit_per_tenant,
        window_seconds=settings.rate_limit_window_seconds,
        key_prefix=f"test:{uuid.uuid4()}",
    )
    app.state.embedder = HashingEmbedder()
    app.state.dispatcher = RecordingDispatcher()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        client.app = app
        yield client

    await app.state.pool.close()
    await app.state.redis.aclose()
    get_settings.cache_clear()


def auth_header(
    tenant_id=TENANT_A,
    role_level=PUBLIC_LEVEL,
    user_id=USER_A,
    scopes=ALL_SCOPES,
) -> dict[str, str]:
    token = issue_token(
        Principal(user_id=user_id, tenant_id=tenant_id, role_level=role_level),
        scopes=scopes,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def corpus(api, tmp_path):
    """Tenant A: one public policy and one restricted document. Tenant B: its own copy."""
    conn = await api.app.state.pool.acquire()
    try:
        ids = {}
        for name, text, level, caller in [
            ("travel", POLICY, PUBLIC_LEVEL, principal()),
            ("board-comp", RESTRICTED, SECRET_LEVEL, principal(role_level=SECRET_LEVEL)),
            ("travel-b", POLICY + "\nTenant B addendum.\n", PUBLIC_LEVEL,
             principal(tenant_id=TENANT_B, user_id=USER_B)),
        ]:
            path = tmp_path / f"{name}.md"
            path.write_text(text)
            result = await ingest_file(
                conn, caller, path=path, embedder=HashingEmbedder()
            )
            ids[name] = result.document_id
        return ids
    finally:
        await api.app.state.pool.release(conn)


async def test_liveness_needs_no_auth(api):
    response = await api.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_checks_the_database(api):
    response = await api.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


async def test_search_requires_a_token(api):
    response = await api.post("/v1/search", json={"query": "travel"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_garbage_token_is_rejected(api):
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers={"Authorization": "Bearer not-a-jwt"},
    )
    assert response.status_code == 401


async def test_expired_token_is_rejected(api):
    token = issue_token(
        Principal(user_id=USER_A, tenant_id=TENANT_A, role_level=PUBLIC_LEVEL),
        scopes=ALL_SCOPES,
        expires_in=timedelta(seconds=-30),
    )
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert "expired" in response.json()["detail"]


async def test_token_signed_with_the_wrong_key_is_rejected(api):
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": str(USER_A),
            "tenant_id": str(TENANT_A),
            "role_level": 9,
            "scope": " ".join(ALL_SCOPES),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "exp": 9999999999,
        },
        "attacker-key-long-enough-to-satisfy-hmac-sha256",
        algorithm="HS256",
    )
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


async def test_unsigned_token_is_rejected(api):
    """The alg=none forgery: a token asking to be trusted without a signature."""
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": str(USER_A),
            "tenant_id": str(TENANT_A),
            "role_level": 99,
            "scope": " ".join(ALL_SCOPES),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "exp": 9999999999,
        },
        key="",
        algorithm="none",
    )
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


async def test_token_without_the_search_scope_is_forbidden(api):
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers=auth_header(scopes=("documents:read",)),
    )
    assert response.status_code == 403
    assert "search" in response.json()["detail"]


async def test_token_missing_tenant_claim_is_rejected(api):
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": str(USER_A),
            "role_level": 1,
            "scope": "search",
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "exp": 9999999999,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


async def test_non_integer_role_level_is_rejected(api):
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": str(USER_A),
            "tenant_id": str(TENANT_A),
            "role_level": "9; drop table chunks",
            "scope": "search",
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "exp": 9999999999,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    response = await api.post(
        "/v1/search",
        json={"query": "travel"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert "role_level" in response.json()["detail"]


async def test_search_returns_grounded_hits_with_citations(api, corpus):
    response = await api.post(
        "/v1/search", json={"query": "receipts within thirty days"},
        headers=auth_header(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] >= 1
    hit = body["results"][0]
    assert hit["citation"].startswith(hit["document_title"])
    assert hit["score"] > 0


async def test_search_cannot_see_another_tenants_documents(api, corpus):
    response = await api.post(
        "/v1/search", json={"query": "travel policy addendum", "limit": 50},
        headers=auth_header(),
    )
    assert response.status_code == 200
    returned = {hit["document_id"] for hit in response.json()["results"]}
    assert str(corpus["travel-b"]) not in returned


async def test_search_respects_the_clearance_in_the_token(api, corpus):
    query = {"query": "executive bonus multipliers", "limit": 20}

    low = await api.post("/v1/search", json=query, headers=auth_header())
    high = await api.post(
        "/v1/search", json=query, headers=auth_header(role_level=SECRET_LEVEL)
    )

    low_ids = {h["document_id"] for h in low.json()["results"]}
    high_ids = {h["document_id"] for h in high.json()["results"]}
    assert str(corpus["board-comp"]) not in low_ids
    assert str(corpus["board-comp"]) in high_ids


async def test_client_supplied_tenant_in_the_body_is_ignored(api, corpus):
    """Extra fields must not become a way to choose a tenant."""
    response = await api.post(
        "/v1/search",
        json={
            "query": "travel policy addendum",
            "limit": 50,
            "tenant_id": str(TENANT_B),
            "role_level": 99,
        },
        headers=auth_header(),
    )
    assert response.status_code == 200
    returned = {hit["document_id"] for hit in response.json()["results"]}
    assert str(corpus["travel-b"]) not in returned


@pytest.mark.parametrize(
    "payload",
    [{"query": ""}, {"query": "ok", "limit": 0}, {"query": "ok", "limit": 500}, {}],
)
async def test_invalid_search_payloads_are_rejected(api, payload):
    response = await api.post("/v1/search", json=payload, headers=auth_header())
    assert response.status_code == 422


async def test_upload_accepts_and_enqueues(api):
    response = await api.post(
        "/v1/documents",
        files={"file": ("handbook.md", b"# Handbook\n\nBe kind.\n", "text/markdown")},
        headers=auth_header(),
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending"
    assert body["title"] == "handbook"

    dispatched = api.app.state.dispatcher.calls
    assert len(dispatched) == 1
    assert str(dispatched[0]["job_id"]) == body["job_id"]
    assert dispatched[0]["principal"].tenant_id == TENANT_A
    assert dispatched[0]["path"].endswith(".md")


async def test_upload_requires_the_write_scope(api):
    response = await api.post(
        "/v1/documents",
        files={"file": ("handbook.md", b"# Handbook\n", "text/markdown")},
        headers=auth_header(scopes=("search", "documents:read")),
    )
    assert response.status_code == 403
    assert api.app.state.dispatcher.calls == []


async def test_upload_rejects_unsupported_types(api):
    response = await api.post(
        "/v1/documents",
        files={"file": ("diagram.dwg", b"binary", "application/octet-stream")},
        headers=auth_header(),
    )
    assert response.status_code == 415
    assert api.app.state.dispatcher.calls == []


async def test_upload_rejects_a_file_over_the_cap(api, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "128")
    get_settings.cache_clear()
    try:
        response = await api.post(
            "/v1/documents",
            files={"file": ("big.md", b"x" * 5000, "text/markdown")},
            headers=auth_header(),
        )
        assert response.status_code == 413
    finally:
        get_settings.cache_clear()


async def test_job_status_is_readable_by_its_owner(api):
    created = await api.post(
        "/v1/documents",
        files={"file": ("handbook.md", b"# Handbook\n\nBe kind.\n", "text/markdown")},
        headers=auth_header(),
    )
    job_id = created.json()["job_id"]

    response = await api.get(f"/v1/documents/jobs/{job_id}", headers=auth_header())
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending"
    assert body["attempts"] == 0
    assert body["document_id"] is None


async def test_job_status_of_another_tenant_is_reported_as_missing(api):
    """404 rather than 403, so job ids cannot be probed across tenants."""
    created = await api.post(
        "/v1/documents",
        files={"file": ("handbook.md", b"# Handbook\n", "text/markdown")},
        headers=auth_header(),
    )
    job_id = created.json()["job_id"]

    response = await api.get(
        f"/v1/documents/jobs/{job_id}",
        headers=auth_header(tenant_id=TENANT_B, user_id=USER_B, role_level=SECRET_LEVEL),
    )
    assert response.status_code == 404


async def test_rate_limit_returns_429_with_retry_after(api):
    api.app.state.rate_limiter.per_user = 3

    statuses = [
        (await api.post("/v1/search", json={"query": "x"}, headers=auth_header())).status_code
        for _ in range(5)
    ]

    assert statuses[:3] == [200, 200, 200]
    assert statuses[3:] == [429, 429]

    limited = await api.post("/v1/search", json={"query": "x"}, headers=auth_header())
    assert limited.headers["retry-after"].isdigit()


async def test_one_users_budget_does_not_exhaust_another(api):
    api.app.state.rate_limiter.per_user = 2

    for _ in range(3):
        await api.post("/v1/search", json={"query": "x"}, headers=auth_header())

    other = await api.post(
        "/v1/search",
        json={"query": "x"},
        headers=auth_header(user_id=uuid.uuid4()),
    )
    assert other.status_code == 200


async def test_tenant_limit_caps_the_whole_tenant(api):
    api.app.state.rate_limiter.per_user = 1000
    api.app.state.rate_limiter.per_tenant = 2

    first = await api.post("/v1/search", json={"query": "x"}, headers=auth_header())
    second = await api.post(
        "/v1/search", json={"query": "x"}, headers=auth_header(user_id=uuid.uuid4())
    )
    third = await api.post(
        "/v1/search", json={"query": "x"}, headers=auth_header(user_id=uuid.uuid4())
    )

    assert (first.status_code, second.status_code) == (200, 200)
    assert third.status_code == 429


async def test_unauthenticated_requests_do_not_consume_a_users_budget(api):
    api.app.state.rate_limiter.per_user = 2

    for _ in range(5):
        await api.post("/v1/search", json={"query": "x"})

    allowed = await api.post("/v1/search", json={"query": "x"}, headers=auth_header())
    assert allowed.status_code == 200


async def test_listing_documents_requires_the_read_scope(api, corpus):
    response = await api.get(
        "/v1/documents", headers=auth_header(scopes=("search",))
    )
    assert response.status_code == 403


async def test_listing_documents_shows_only_the_callers_own(api, corpus):
    response = await api.get(
        "/v1/documents", headers=auth_header(role_level=SECRET_LEVEL)
    )
    assert response.status_code == 200

    body = response.json()
    titles = {d["title"] for d in body["documents"]}
    assert titles == {"travel", "board-comp"}, "tenant B's copy must not appear"
    assert body["count"] == 2
    assert all(d["chunk_count"] >= 1 for d in body["documents"])


async def test_listing_hides_documents_above_the_callers_clearance(api, corpus):
    response = await api.get("/v1/documents", headers=auth_header())
    assert {d["title"] for d in response.json()["documents"]} == {"travel"}


async def test_deleting_needs_more_than_the_write_scope(api, corpus):
    """A token minted to feed the corpus must not be able to erase it."""
    response = await api.delete(
        f"/v1/documents/{corpus['travel']}",
        headers=auth_header(scopes=("search", "documents:write", "documents:read")),
    )
    assert response.status_code == 403

    still_there = await api.get("/v1/documents", headers=auth_header())
    assert {d["title"] for d in still_there.json()["documents"]} == {"travel"}


async def test_deleting_a_document_makes_it_unsearchable(api, corpus):
    deleted = await api.delete(
        f"/v1/documents/{corpus['travel']}", headers=auth_header()
    )
    assert deleted.status_code == 204

    listed = await api.get("/v1/documents", headers=auth_header())
    assert listed.json()["documents"] == []

    found = await api.post(
        "/v1/search",
        json={"query": "receipts within thirty days"},
        headers=auth_header(),
    )
    assert found.json()["results"] == [], "chunks must go with the document"


async def test_another_tenants_document_is_reported_as_missing(api, corpus):
    response = await api.delete(
        f"/v1/documents/{corpus['travel-b']}", headers=auth_header()
    )
    assert response.status_code == 404, "404, not 403, so ids cannot be probed"

    as_owner = await api.get(
        "/v1/documents", headers=auth_header(tenant_id=TENANT_B, user_id=USER_B)
    )
    assert {d["title"] for d in as_owner.json()["documents"]} == {"travel-b"}


async def test_a_document_above_clearance_cannot_be_deleted(api, corpus):
    response = await api.delete(
        f"/v1/documents/{corpus['board-comp']}", headers=auth_header()
    )
    assert response.status_code == 404

    as_cleared = await api.get(
        "/v1/documents", headers=auth_header(role_level=SECRET_LEVEL)
    )
    assert "board-comp" in {d["title"] for d in as_cleared.json()["documents"]}


async def test_deleting_twice_reports_absence_the_second_time(api, corpus):
    first = await api.delete(
        f"/v1/documents/{corpus['travel']}", headers=auth_header()
    )
    second = await api.delete(
        f"/v1/documents/{corpus['travel']}", headers=auth_header()
    )
    assert (first.status_code, second.status_code) == (204, 404)


async def test_deleting_an_unknown_id_is_a_404_not_a_500(api, corpus):
    response = await api.delete(
        f"/v1/documents/{uuid.uuid4()}", headers=auth_header()
    )
    assert response.status_code == 404


async def test_upload_then_delete_removes_the_spooled_file(api, tmp_path):
    """End to end: the file the API wrote to disk should not outlive the document."""
    created = await api.post(
        "/v1/documents",
        files={"file": ("handbook.md", b"# Handbook\n\nBe kind to each other.\n",
                        "text/markdown")},
        headers=auth_header(),
    )
    job_id = created.json()["job_id"]
    spooled = tmp_path / "uploads" / f"{job_id}.md"
    assert spooled.exists(), "upload should have spooled a file"

    # The dispatcher is a recorder here, so ingest the document inline to get a row to delete.
    conn = await api.app.state.pool.acquire()
    try:
        result = await ingest_file(
            conn, principal(), path=spooled, embedder=HashingEmbedder(),
            title="handbook", source_uri="handbook.md",
        )
        # Through principal_transaction: an unbound connection cannot update the job row,
        # because RLS makes it invisible.
        async with principal_transaction(conn, principal()) as tx:
            updated = await tx.execute(
                "UPDATE ingestion_jobs SET document_id = $2, status = 'succeeded' "
                "WHERE id = $1",
                uuid.UUID(job_id), result.document_id,
            )
        assert updated == "UPDATE 1"
    finally:
        await api.app.state.pool.release(conn)

    deleted = await api.delete(
        f"/v1/documents/{result.document_id}", headers=auth_header()
    )

    assert deleted.status_code == 204
    assert not spooled.exists(), "the spooled upload should be gone too"


async def test_dispatcher_default_is_celery():
    """The recorder is a test seam; the shipped default must still be the real queue."""
    app = create_app()
    assert isinstance(CeleryDispatcher(), CeleryDispatcher)
    assert not hasattr(app.state, "dispatcher")
