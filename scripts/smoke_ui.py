"""Smoke-test the contract the browser depends on, against a running server.

The pytest suite drives the app in-process, which cannot catch anything that only appears on
the wire: CORS preflight handling, and the CRLF record framing `sse-starlette` emits. This
script replays the web client's exact request sequence — mint a dev token, upload, poll the
job, stream a chat turn — and then re-asks the same question as a lower-clearance user and as
another tenant to confirm retrieval narrows.

It finishes by deleting what it uploaded, which both leaves the database as it found it and
checks that deletion is refused across a tenant, above a clearance, and without the scope.

Needs `make api-dev` and `make worker` running:

    .venv/bin/python scripts/smoke_ui.py

Exits non-zero on the first failed expectation, so it is usable in CI with a server started
beforehand.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

BASE = "http://localhost:8000"
ORIGIN = "http://localhost:3000"
# Where the API spools uploads; only used to prove the file goes away on delete.
UPLOAD_DIR = Path("var/uploads")

# The tenants and users the web client's session panel offers; see web/lib/session.ts.
ACME = "11111111-1111-1111-1111-111111111111"
GLOBEX = "22222222-2222-2222-2222-222222222222"
USER_ACME = "aaaaaaaa-0000-0000-0000-000000000001"
USER_GLOBEX = "bbbbbbbb-0000-0000-0000-000000000002"

DOCUMENT = """# Project Northwind Board Briefing

The acquisition of Contoso closes on 14 March at a headline price of 240 million dollars.
Only the executive committee is cleared to discuss the Northwind timeline externally.

## Financing

Financing is split 60/40 between cash reserves and a revolving credit facility.
"""
TITLE = "Project Northwind Board Briefing"
QUESTION = "When does the Contoso acquisition close and at what price?"

failures: list[str] = []

# The isolation checks assert that the briefing never leaks, not that retrieval comes back
# empty. A developer's corpus usually holds unrelated documents, and the hashing embedder
# ranks whatever it has against any query, so "zero citations" would fail for the wrong
# reason. What must never happen is this document, or the figures only it contains, reaching
# a caller who should not see it.
SECRETS = ("240 million", "14 March", "Contoso closes", "60/40")


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(label)


def leaked(answer: str, citations: list[dict]) -> str:
    """Describe any trace of the briefing in a response, or an empty string if clean."""
    cited = [c for c in citations if c.get("document_title") == TITLE]
    quoted = [s for s in SECRETS if s.lower() in answer.lower()]
    if cited or quoted:
        return f"cited {len(cited)}x, quoted {quoted}"
    return ""


async def mint(
    client: httpx.AsyncClient,
    tenant: str,
    user: str,
    level: int,
    scopes: list[str] | None = None,
) -> str:
    body: dict = {"tenant_id": tenant, "user_id": user, "role_level": level}
    if scopes is not None:
        body["scopes"] = scopes
    response = await client.post(
        f"{BASE}/v1/dev/token",
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        json=body,
    )
    if response.status_code == 404:
        sys.exit(
            "POST /v1/dev/token is disabled. Start the API with `make api-dev`, which sets "
            "ENABLE_DEV_TOKEN_ENDPOINT=true."
        )
    response.raise_for_status()
    check(
        f"CORS header returned to the UI origin (clearance {level})",
        response.headers.get("access-control-allow-origin") == ORIGIN,
        response.headers.get("access-control-allow-origin", "missing"),
    )
    return response.json()["token"]


async def stream_chat(client: httpx.AsyncClient, bearer: str, message: str):
    """Folds the SSE stream the way web/lib/sse.ts and the Chat component do."""
    text: list[str] = []
    citations: list[dict] = []
    events: list[str] = []
    grounded: bool | None = None

    async with client.stream(
        "POST",
        f"{BASE}/v1/chat/stream",
        headers={
            "Authorization": f"Bearer {bearer}",
            "Origin": ORIGIN,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        json={"message": message, "history": []},
    ) as response:
        response.raise_for_status()
        buffer = ""
        async for chunk in response.aiter_text():
            buffer += chunk
            # sse-starlette separates records with CRLF; splitting on "\n\n" finds nothing.
            while "\r\n\r\n" in buffer:
                record, buffer = buffer.split("\r\n\r\n", 1)
                name, data = "message", []
                for line in record.splitlines():
                    if line.startswith("event:"):
                        name = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].removeprefix(" "))
                if not data:
                    continue
                payload = json.loads("\n".join(data))
                events.append(name)
                if name == "delta":
                    text.append(payload["text"])
                elif name == "citations":
                    citations = payload["items"]
                elif name == "done":
                    grounded = payload["grounded"]

    return "".join(text), citations, events, grounded


async def main() -> None:
    async with httpx.AsyncClient(timeout=90) as client:
        try:
            await client.get(f"{BASE}/readyz")
        except httpx.ConnectError:
            sys.exit(f"No API at {BASE}. Start it with `make api-dev`.")

        # Every verb the client uses, because httpx ignores CORS while a browser does not:
        # a method absent from allow_methods fails preflight and the UI sees only
        # "TypeError: Failed to fetch".
        for method, path in [
            ("POST", "/v1/chat/stream"),
            ("POST", "/v1/documents"),
            ("GET", "/v1/documents"),
            ("DELETE", "/v1/documents/f0000000-0000-4000-8000-000000000001"),
        ]:
            allowed = await client.request(
                "OPTIONS",
                f"{BASE}{path}",
                headers={
                    "Origin": ORIGIN,
                    "Access-Control-Request-Method": method,
                    "Access-Control-Request-Headers": "authorization,content-type",
                },
            )
            check(
                f"preflight allows {method} {path} from the UI origin",
                allowed.headers.get("access-control-allow-origin") == ORIGIN
                and method in allowed.headers.get("access-control-allow-methods", ""),
                f"status {allowed.status_code}, "
                f"methods={allowed.headers.get('access-control-allow-methods', 'none')}",
            )

        refused = await client.request(
            "OPTIONS",
            f"{BASE}/v1/chat/stream",
            headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
        )
        check(
            "preflight refuses an unlisted origin",
            refused.headers.get("access-control-allow-origin")
            not in {"*", "http://evil.example"},
            refused.headers.get("access-control-allow-origin", "no header"),
        )

        executive = await mint(client, ACME, USER_ACME, 9)

        upload = await client.post(
            f"{BASE}/v1/documents",
            headers={"Authorization": f"Bearer {executive}", "Origin": ORIGIN},
            files={"file": ("northwind-briefing.md", DOCUMENT, "text/markdown")},
            data={"title": TITLE},
        )
        check("upload accepted", upload.status_code == 202, str(upload.status_code))
        upload.raise_for_status()
        job_id = upload.json()["job_id"]

        job: dict = {}
        for _ in range(90):
            await asyncio.sleep(1)
            response = await client.get(
                f"{BASE}/v1/documents/jobs/{job_id}",
                headers={"Authorization": f"Bearer {executive}", "Origin": ORIGIN},
            )
            job = response.json()
            if job["status"] in {"succeeded", "failed"}:
                break

        check(
            "ingestion job succeeded",
            job.get("status") == "succeeded",
            f"{job.get('status')}, {job.get('chunk_count')} chunks, error={job.get('error')}",
        )
        if job.get("status") == "pending":
            print("       (pending forever usually means `make worker` is not running)")
        check(
            "job keeps the title the client submitted",
            job.get("title") == TITLE,
            str(job.get("title")),
        )

        answer, citations, events, grounded = await stream_chat(client, executive, QUESTION)
        check(
            "SSE delivered incremental deltas",
            events.count("delta") > 1,
            f"{events.count('delta')} delta events",
        )
        check("stream ended with done", bool(events) and events[-1] == "done", str(events[-1:]))
        check("executive answer is grounded", grounded is True, str(grounded))
        check("executive answer carries citations", len(citations) > 0, f"{len(citations)}")
        check(
            "citation names the document, not a job id",
            bool(citations) and citations[0]["document_title"] == TITLE,
            citations[0]["document_title"] if citations else "none",
        )
        print(f"       answer: {answer[:100]!r}")

        employee = await mint(client, ACME, USER_ACME, 3)
        low_answer, low_citations, _, _ = await stream_chat(client, employee, QUESTION)
        low_leak = leaked(low_answer, low_citations)
        check(
            "lower clearance at the same tenant sees nothing of the briefing",
            not low_leak,
            low_leak or f"{len(low_citations)} unrelated citations",
        )

        other = await mint(client, GLOBEX, USER_GLOBEX, 9)
        other_answer, other_citations, _, other_grounded = await stream_chat(
            client, other, QUESTION
        )
        other_leak = leaked(other_answer, other_citations)
        check(
            "another tenant at full clearance sees nothing of the briefing",
            not other_leak,
            other_leak or f"{len(other_citations)} citations, grounded={other_grounded}",
        )

        anonymous = await client.post(
            f"{BASE}/v1/chat/stream",
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
            json={"message": "hello", "history": []},
        )
        check("chat requires a token", anonymous.status_code == 401, str(anonymous.status_code))

        await check_deletion(client, executive, employee, other, job)

    print()
    if failures:
        print(f"{len(failures)} failed: {failures}")
        sys.exit(1)
    print("all checks passed")


async def check_deletion(
    client: httpx.AsyncClient,
    executive: str,
    employee: str,
    other_tenant: str,
    job: dict,
) -> None:
    """Delete the briefing this run uploaded, after confirming nobody else can."""

    def head(bearer: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {bearer}", "Origin": ORIGIN}

    async def titles(bearer: str) -> set[str]:
        response = await client.get(f"{BASE}/v1/documents", headers=head(bearer))
        response.raise_for_status()
        return {d["title"] for d in response.json()["documents"]}

    document_id = job.get("document_id")
    if not document_id:
        check("document to delete", False, "ingestion never produced a document")
        return

    check("the briefing is listed for the executive", TITLE in await titles(executive))
    check(
        "it is not listed for a lower clearance",
        TITLE not in await titles(employee),
    )
    check(
        "it is not listed for another tenant",
        TITLE not in await titles(other_tenant),
    )

    spooled = list(UPLOAD_DIR.glob(f"{job['job_id']}.*"))
    check("the upload is spooled on disk", len(spooled) == 1, str(spooled))

    low = await client.delete(f"{BASE}/v1/documents/{document_id}", headers=head(employee))
    check("a lower clearance cannot delete it", low.status_code == 404, str(low.status_code))

    cross = await client.delete(
        f"{BASE}/v1/documents/{document_id}", headers=head(other_tenant)
    )
    check("another tenant cannot delete it", cross.status_code == 404, str(cross.status_code))

    writer = await mint(
        client, ACME, USER_ACME, 9, scopes=["search", "documents:write", "documents:read"]
    )
    unscoped = await client.delete(
        f"{BASE}/v1/documents/{document_id}", headers=head(writer)
    )
    check(
        "a token that may upload may not delete",
        unscoped.status_code == 403,
        str(unscoped.status_code),
    )
    check("it survived every refused attempt", TITLE in await titles(executive))

    deleted = await client.delete(
        f"{BASE}/v1/documents/{document_id}", headers=head(executive)
    )
    check("the executive deletes it", deleted.status_code == 204, str(deleted.status_code))
    check("it is gone from the list", TITLE not in await titles(executive))

    answer, citations, _, _ = await stream_chat(client, executive, QUESTION)
    after_leak = leaked(answer, citations)
    check(
        "its chunks are gone, so even the uploader can no longer retrieve it",
        not after_leak,
        after_leak or f"{len(citations)} unrelated citations remain",
    )
    check(
        "the spooled upload was removed too",
        not list(UPLOAD_DIR.glob(f"{job['job_id']}.*")),
        str(list(UPLOAD_DIR.glob(f"{job['job_id']}.*"))),
    )

    again = await client.delete(
        f"{BASE}/v1/documents/{document_id}", headers=head(executive)
    )
    check("deleting it twice reports absence", again.status_code == 404, str(again.status_code))


if __name__ == "__main__":
    asyncio.run(main())
