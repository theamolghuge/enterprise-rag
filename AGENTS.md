# Enterprise RAG Platform

Secure, role-aware Retrieval-Augmented Generation over internal company knowledge. Every
answer must be grounded in documents the authenticated user is actually allowed to see,
streamed back with low latency, optionally over voice.

**Status:** Phases 1 to 5a are built and tested: schema and Row-Level Security, async
ingestion, the FastAPI gateway with hybrid retrieval, the streaming agent, and a Next.js web
client in `web/`. The voice interface (Phase 5b) does not exist yet. The documents in `docs/`
are the source of truth for intended design; treat them as the spec, and update them when a
decision changes. See `docs/roadmap.md` for the active phase.

## The one rule that matters

Access control is enforced in the database, not in application code. A retrieval query
must never be the thing that decides what a user can see — PostgreSQL Row-Level Security
decides, and the query simply cannot return rows outside the caller's tenant and role
level. If you find yourself writing a Python-side filter to hide documents, that is a bug
in the schema, not a feature of the endpoint.

## Stack

| Layer | Choice |
| --- | --- |
| Frontend | Next.js 16 App Router, TypeScript, Tailwind 4; SSE over `fetch` |
| Voice | OpenAI Realtime API over WebRTC (not built) |
| API | FastAPI, JWT/OAuth2 auth, RBAC, rate limiting |
| Background work | Celery with Redis as broker |
| Storage & vectors | PostgreSQL with `pgvector` (HNSW index) and `pg_trgm` |
| DB access | `asyncpg` connection pooling |
| Embeddings | `text-embedding-3-small` |
| Orchestration | LLM agent with function/tool calling |
| LLM providers | `openai`, `openrouter` (same client, different base URL), or `canned` |

One database holds relational data, document metadata, and embeddings. This is
deliberate: it keeps ingestion transactional and lets RLS cover vectors and metadata with
a single policy set, instead of trying to mirror permissions into a separate vector store.

## Where things go

```
docs/architecture.md   Layer-by-layer system design and request/ingestion flows
docs/data-model.md     Schema, RLS policies, indexing and hybrid search strategy
docs/roadmap.md        Implementation phases, ordered, with acceptance criteria
docs/decisions.md      Architectural decisions and the reasoning behind them
docs/glossary.md       Project vocabulary (tenant, role_level, chunk, ...)

app/config.py          Settings from environment; EMBEDDING_DIM must match the schema
app/db.py              Pool, pgvector codec, and principal_transaction (bind RLS here)
app/parsers.py         Text extraction for pdf/docx/txt/md
app/chunking.py        Structure-aware chunker with heading repetition and overlap
app/embeddings.py      OpenAI embedder, plus a deterministic offline one for tests
app/retrieval.py       Hybrid RRF search; also the Phase 4 agent's retrieval tool
app/ingestion/         Celery app, task, pipeline, and job status tracking
app/agent/             LLM clients, retrieval tool, prompt, orchestrator loop
app/api/               FastAPI gateway: security, deps, ratelimit, routes
app/api/routes/dev.py  Dev-only token minting; 404s unless explicitly enabled
web/lib/sse.ts         SSE parser over fetch (EventSource cannot POST or send a token)
web/lib/api.ts         Typed API client; every call carries the session bearer token
web/lib/session.ts     Tenant/clearance switcher backed by the dev token endpoint
web/lib/citations.ts   Splits [1] markers out of answer text (pure, so Node can test it)
web/components/        Chat transcript, answer renderer, knowledge panel, session panel
db/migrations/         Numbered SQL migrations, applied in filename order
scripts/migrate.py     Migration runner (connects as owner; prints an RLS status report)
scripts/ingest.py      Submit a document; --sync runs inline with no broker
scripts/mint_token.py  Mint a development JWT
tests/                 pytest suite; test_rls_isolation.py guards tenant/role isolation
docker-compose.yml     Local Postgres 17 + pgvector on :5433, Redis on :6380
```

## Running it

```bash
make setup     # uv venv + dependencies
make db-up     # start Postgres and Redis, wait for readiness
make migrate   # apply pending migrations to the development database
make db-test   # create and migrate rag_test (a dependency of `make test`)
make test      # run the suite (offline: EMBEDDING_PROVIDER defaults to hashing)
make worker    # Celery ingestion worker
make api       # uvicorn on :8000, docs at /docs

make web-install  # npm install in web/
make api-dev      # the API the UI expects: dev tokens, CORS, offline providers
make web          # Next dev server on :3000
```

The UI needs `make api-dev` rather than `make api`: it mints its token from
`POST /v1/dev/token`, which 404s unless `ENABLE_DEV_TOKEN_ENDPOINT` is set. Frontend checks
are `npm test` (SSE parser), `npm run typecheck`, and `npm run build`, all in `web/`.

Set `EMBEDDING_PROVIDER=hashing` and `LLM_PROVIDER=canned` for offline work. Both are
deterministic stand-ins with no semantic meaning: right for tests and for developing against
the real SSE contract, wrong for a real corpus or judging answer quality.

## Conventions

- Python: `async def` for anything touching the network or database. Type hints
  everywhere. Pydantic models at API boundaries.
- Every query against `documents`, `chunks`, or `ingestion_jobs` goes through
  `app.db.principal_transaction`. Nothing else binds the principal, and an unbound
  connection sees nothing.
- Never hold a database connection across an LLM or embedding call; acquire late, release
  early.
- Ingestion is always asynchronous. HTTP handlers enqueue Celery tasks and return a job
  id; they never parse or embed inline.
- `tenant_id` and `role_level` come from the verified token only. Never accept them in a
  request body, query string, or header, and never add them to a Pydantic request model.
- Report another tenant's resource as 404, not 403, so ids cannot be probed. This includes a
  document above the caller's clearance, and it comes for free: RLS hides the row, the
  statement matches nothing, and the handler reports absence without inspecting anything.
- Destructive operations get their own scope. `documents:delete` is separate from
  `documents:write` so an ingestion token cannot erase the corpus it feeds. When adding one,
  update `app/api/routes/dev.py`, `scripts/mint_token.py`, and `ALL_SCOPES` in `tests/test_api.py`.
- Deleting stored data must delete everything derived from it, including files on disk. An
  orphaned chunk still holds the text and its embedding, so a half-deletion is a disclosure.
  Rebuild file paths from a UUID and a configured directory, never from a database value.
- Agent tools take a principal and run with it. Never give a tool its own credentials, and
  never add a tenant or role parameter to a tool schema.
- Any model configured in `LLM_MODEL` must support tool calling. Without it the agent cannot
  search and answers from model recall while looking perfectly normal; only `grounded` gives
  it away. For OpenRouter, check `supported_parameters` for `tools` in its models endpoint.
- `OPENROUTER_API_KEY` is for chat, `OPENAI_API_KEY` for embeddings. OpenRouter has no
  embedding models, so the two are not interchangeable.
- In Celery code, `run_async` may only be called from the task body. Calling it from inside
  a coroutine re-enters the worker's event loop and raises.
- Nothing in `scripts/` may be named after a standard library module (`token.py`,
  `types.py`); that directory joins `sys.path` and the shadowing breaks imports.
- Anything that weakens the security model for convenience must be off by default, gated on
  an explicit environment variable, and warn on startup while it is on. `POST /v1/dev/token`
  is the pattern to copy.
- `CORS_ORIGINS` is an explicit list, never `*`: the browser sends a bearer token, and a
  wildcard would let any page spend a signed-in user's session.
- Adding a route with a verb the API has not served before means adding it to `allow_methods`
  in `app/api/main.py`. A missing method fails the browser's preflight, and the UI sees only
  `TypeError: Failed to fetch` — no status, no mention of CORS. `httpx` ignores CORS entirely,
  so neither the test suite nor `scripts/smoke_ui.py` catches this unless it preflights the
  verb explicitly; both now do.
- The frontend renders what the API returns and decides nothing about access. It may show
  the session's tenant and clearance, but must never filter results by them — that filtering
  already happened in the database, and duplicating it in TypeScript invites the two to
  disagree.
- Answer text is Markdown and is untrusted: it is model output derived from documents any
  tenant can upload. Render it through `web/components/Answer.tsx`. Never add `rehype-raw`,
  never use `dangerouslySetInnerHTML`, or an uploaded file becomes script in another user's page.
- SSE in the browser goes through `readEventStream` in `web/lib/sse.ts`, not `EventSource`,
  which cannot issue a POST or set an `Authorization` header. `sse-starlette` frames records
  with CRLF; a parser that splits only on `\n\n` sees a healthy stream as zero events.
- Secrets come from environment variables. No credentials, tenant ids, or real document
  content in the repository or in test fixtures.
- `app/config.py` loads `.env`, and real environment variables win over it. Loading is
  skipped under pytest so the suite cannot depend on a developer's local file; test
  environment belongs in `tests/conftest.py`. Treat an empty value as unset for any secret.
- The suite truncates tables, so it runs only against `rag_test` and refuses any database
  whose name does not end in `_test`. Never point it at the development database, and never
  relax that check — `make test` already creates and migrates its own.
- Classify a retry on what an error means, not on its status code. OpenAI returns 429 both
  for throttling, which clears, and for an exhausted balance, which never does; see
  `app/openai_errors.py`. A permanent failure's message should name what would fix it.
- Every retrieval path needs a test proving a user from tenant A cannot retrieve a chunk
  from tenant B, and that a low-`role_level` user cannot retrieve a privileged chunk.

## Before you start a task

Read `docs/roadmap.md` to see which phase is active and what is already done, then read
the specific doc for the layer you are touching. If your change contradicts a documented
decision, record the change in `docs/decisions.md` rather than leaving the docs stale.
