# Enterprise RAG Platform

A secure, role-aware Retrieval-Augmented Generation platform for querying internal company
knowledge. Answers are grounded in documents the authenticated user is actually permitted
to see, streamed with low latency, optionally over voice.

Access control is enforced by PostgreSQL Row-Level Security rather than by application
code. A retrieval query does not decide what a user may see; the database makes rows
outside the caller's tenant and clearance unreturnable.

## Stack

Next.js/React client over SSE or WebSockets (voice via the OpenAI Realtime API and WebRTC),
a FastAPI gateway handling JWT/OAuth2, RBAC and rate limiting, Celery workers with Redis for
asynchronous document ingestion, and PostgreSQL with `pgvector` holding relational data,
chunk metadata, and embeddings together.

## Status

Phases 1 to 5a are implemented and tested: the schema and RLS policies, async ingestion, the
FastAPI gateway with hybrid retrieval, the streaming agent with citations, and the Next.js web
client. The voice interface is not built yet. `docs/roadmap.md` tracks the phases.

## Quick start

Requires Docker and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
make setup     # create .venv (Python 3.12) and install dependencies
make db-up     # start Postgres 17 + pgvector on :5433 and Redis on :6380
make migrate   # apply migrations, then print an RLS status report
make test      # the suite, offline: no API key or network needed
```

`.env` configures the application; a real environment variable overrides it. The test suite
ignores it deliberately, so a local setting cannot change what passes.

`make test` runs against a separate `rag_test` database, which it creates and migrates first,
because the suite truncates tables between tests. It refuses to start against any database
whose name does not end in `_test`, so your development corpus is safe from it.

`make db-reset` destroys the volume and rebuilds from scratch. `make psql` opens a shell on
the database. Ports are shifted off the defaults (5433, 6380) so a locally installed
Postgres or Redis can keep 5432 and 6379.

## Ingesting a document

The web UI and `POST /v1/documents` are the usual routes. `scripts/ingest.py` skips both, and
with `--sync` it runs inline, needing no broker or worker:

```bash
EMBEDDING_PROVIDER=hashing .venv/bin/python scripts/ingest.py samples/travel-policy.md \
    --tenant aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa \
    --user   11111111-1111-4111-8111-111111111111 \
    --role-level 1 --sync
```

Without `--sync` it enqueues, and `make worker` (in another terminal) processes the queue.
Progress lands in `ingestion_jobs`, which is what a client will poll after an upload returns
202. Re-submitting the same file is a no-op: ingestion is idempotent on a content hash, so
an at-least-once redelivery cannot duplicate the corpus.

`EMBEDDING_PROVIDER=hashing` generates deterministic vectors locally with no API call. They
carry no semantic meaning, so use it for development and tests and never for a real corpus;
set `EMBEDDING_PROVIDER=openai` with an `OPENAI_API_KEY` for that.

## Using the API

`make api` serves on port 8000 with interactive docs at `/docs`. Every endpoint except the
health checks needs a bearer token; a real deployment gets these from its identity provider,
and `scripts/mint_token.py` stands in locally.

```bash
export TOKEN=$(.venv/bin/python scripts/mint_token.py \
    --tenant aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa \
    --user   11111111-1111-4111-8111-111111111111 \
    --role-level 1)

curl -X POST localhost:8000/v1/documents -H "Authorization: Bearer $TOKEN" \
     -F "file=@samples/travel-policy.md" -F "title=Global Travel Policy 2026"

curl -X POST localhost:8000/v1/search -H "Authorization: Bearer $TOKEN" \
     -H 'content-type: application/json' \
     -d '{"query":"receipts within thirty days","limit":3}'
```

Upload returns 202 with a job id to poll at `/v1/documents/jobs/{id}`; `make worker` must be
running to process it. Search returns fused hits with citations, filtered to the tenant and
clearance in the token. Requests are rate limited per user and per tenant, answering 429 with
a `Retry-After` header.

`GET /v1/documents` lists what the caller may see, and `DELETE /v1/documents/{id}` removes one
along with its chunks, its embeddings, and the file the upload spooled:

```bash
curl localhost:8000/v1/documents -H "Authorization: Bearer $TOKEN"
curl -X DELETE localhost:8000/v1/documents/$ID -H "Authorization: Bearer $TOKEN"
```

Scopes are `search`, `documents:write`, `documents:read`, and `documents:delete`; a token
missing one gets a 403. Deleting is a separate scope from writing so a token minted to feed
the corpus cannot erase it. A document belonging to another tenant, or classified above the
caller's clearance, answers 404 rather than 403 — it is invisible, so ids cannot be probed.

## Asking questions

`POST /v1/chat/stream` streams a grounded answer over Server-Sent Events. Set
`LLM_PROVIDER=canned` to exercise the streaming path with no API key, or point it at a real
model: `openai` with an `OPENAI_API_KEY`, or `openrouter` with an `OPENROUTER_API_KEY` for a
catalogue of models including free ones, such as `inclusionai/ling-3.0-tiny:free`.

Whichever model you choose must support tool calling, because the agent retrieves by requesting
a tool call. A model without it cannot search and will answer from its own recall while looking
entirely normal — `grounded: false` is the only signal. OpenRouter publishes the capability per
model in `supported_parameters` at `https://openrouter.ai/api/v1/models`.

```bash
curl -N -X POST localhost:8000/v1/chat/stream -H "Authorization: Bearer $TOKEN" \
     -H 'content-type: application/json' \
     -d '{"message":"When must receipts be submitted?"}'
```

```
event: tool_call
data: {"name": "search_knowledge_base", "query": "When must receipts be submitted?"}

event: delta
data: {"text": "Receipts are due within "}

event: citations
data: {"items": [{"index": 1, "document_title": "Global Travel Policy 2026", "ordinal": 1, ...}]}

event: done
data: {"finish_reason": "stop", "steps": 2, "grounded": true}
```

Event names are `status`, `tool_call`, `tool_result`, `delta`, `citations`, `done`, and
`error`. `POST /v1/chat` returns the same content as one JSON body for clients that cannot
consume SSE.

The `grounded` flag is false when no search returned anything, which lets a client distinguish
a corpus-backed answer from one the model produced unaided. The agent's retrieval tool runs
with the caller's identity and its schema has no tenant parameter, so a question — or an
instruction planted inside an uploaded document — cannot reach data the user could not read
directly.

## The web UI

Three terminals, and no API key needed:

```bash
make worker    # ingestion
make api-dev   # API on :8000 with dev tokens, CORS for :3000, offline providers
make web-install && make web   # Next dev server on :3000
```

Open `http://localhost:3000`, drop a document into the left panel, and ask about it once the
job reports `succeeded`. The answer streams token by token above its citations, with a badge
showing whether it was grounded in retrieved text.

With `LLM_PROVIDER=canned` the retrieval and citations are real but the prose is not: the stub
streams one fixed sentence and never reads the passages, so expect "Based on the retrieved
excerpts, here is what the knowledge base says [1]." regardless of the question. Put a real
`OPENAI_API_KEY` in `.env` with `LLM_PROVIDER=openai` for answers that reflect your documents.

The session panel is the interesting part. Upload a document as an Executive at Acme Corp,
then drop to Employee clearance and ask the same question: the answer comes back ungrounded
with no citations, because Row-Level Security made those chunks unreturnable. Switch to
Globex at full clearance and the same thing happens. Nothing in the frontend implements that
filtering — it cannot see the rows to hide them.

`make api-dev` rather than `make api` because the UI mints its token from
`POST /v1/dev/token`, which mints a token for any tenant at any clearance without
authentication. It 404s unless `ENABLE_DEV_TOKEN_ENDPOINT=true`, and the API warns on startup
while it is on. Real deployments leave it off and get tokens from their identity provider.

In `web/`: `npm test` runs the SSE parser tests, `npm run typecheck`, `npm run build`.

## Layout

```
app/             Config, database access, parsers, chunker, embedders, retrieval
app/ingestion/   Celery app, task, pipeline, job tracking
app/agent/       LLM clients, retrieval tool, system prompt, orchestrator
app/api/         FastAPI gateway: security, dependencies, rate limiting, routes
db/migrations/   Numbered SQL migrations
scripts/         Migration runner, ingestion CLI, dev token minter
tests/           pytest suite: RLS isolation, chunking, ingestion, retrieval, API
web/             Next.js client: chat, upload, session switcher
web/lib/         API client, SSE parser (with tests), session hook
docs/            Architecture, data model, roadmap, decisions, glossary
samples/         Example documents to ingest
AGENTS.md        Orientation for AI agents working in this repo
```

## The security model in one paragraph

The API resolves a JWT to a principal (`user_id`, `tenant_id`, `role_level`) and binds
`app.tenant_id` and `app.role_level` as transaction-local settings on the connection that
will serve the request. Policies on `documents` and `chunks` compare every row against
those settings, so a query with no tenant predicate still returns only permitted rows, and
an unbound principal returns nothing at all. The pool authenticates as `rag_app`, which is
deliberately not a superuser, not `BYPASSRLS`, and not the table owner — any of those would
make the policies decorative. Details in `docs/data-model.md`.

## Documentation

- `docs/architecture.md` — the four layers and the end-to-end query path
- `docs/data-model.md` — schema, RLS policies, indexes, hybrid search
- `docs/roadmap.md` — phases with acceptance criteria
- `docs/decisions.md` — why RLS over application filtering, why one database
- `docs/glossary.md` — project vocabulary
