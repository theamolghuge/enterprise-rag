# Architecture

Four layers, each with a narrow responsibility. Requests flow down; retrieved context
flows back up.

## 1. Client and API gateway

**Frontend** — Next.js App Router in `web/`, built in Phase 5a. Text answers arrive token by
token over Server-Sent Events so the user sees output within a few hundred milliseconds. The
client consumes the stream with `fetch` rather than `EventSource`, which cannot issue a POST
or attach a bearer token, and renders the agent's own events — the search it ran, the
passages it retrieved, the answer, the citations, and whether the answer was grounded.

The client is a renderer, not a policy layer. It displays the session's tenant and clearance
but never filters on them: that decision was already made by the database, and a second
filter in TypeScript could only ever disagree with the first. Its token comes from the
identity provider in a real deployment, and from the gated `POST /v1/dev/token` locally.

**Voice UI** (not built) — the OpenAI Realtime API over WebRTC, which keeps audio off our
servers and avoids adding round trips to the speech path. The browser cannot hold the API
key, so a session endpoint will have to mint ephemeral credentials server-side.

**API gateway (FastAPI)** — the only public surface, in `app/api/`. It performs three things
before any business logic runs, in this order:

1. Validates the JWT / OAuth2 token and resolves it to a principal: `user_id`,
   `tenant_id`, `role_level`. The algorithm is pinned rather than read from the token
   header, and the token is the only source of tenant and clearance.
2. Applies role-based authorization to the requested operation via token scopes
   (`search`, `documents:write`, `documents:read`, `documents:delete`). Deleting is scoped
   apart from writing: an ingestion token should not be able to erase the corpus it feeds.
3. Applies rate limiting, per user and per tenant, so one tenant cannot exhaust embedding
   or LLM quota for everyone else.

The order matters: a rejected token costs nothing, and an unauthenticated caller never
spends a known user's rate-limit budget.

The resolved principal is then bound to the database session (see `docs/data-model.md`),
which is what makes Row-Level Security effective downstream.

Endpoints are `POST /v1/search`, `POST /v1/chat` and `POST /v1/chat/stream`,
`POST /v1/documents`, `GET /v1/documents`, `DELETE /v1/documents/{id}`,
`GET /v1/documents/jobs/{id}`, and the unauthenticated `/healthz` and `/readyz`. Liveness
touches no dependency, so a database blip does not get the container restarted into the same
blip.

Deletion is the one operation that erases rather than adds, and it leans on the same policy as
everything else: the RLS policy is `FOR ALL`, so its `USING` clause governs `DELETE` too, and a
row the caller cannot see is a row they cannot remove. Chunks and embeddings follow by
`ON DELETE CASCADE`, and the API also unlinks the file the upload spooled — a user who deletes
a document should not leave the original sitting on a server volume.

## 2. Ingestion and processing engine

Document ingestion is slow and bursty: parsing a large PDF and embedding hundreds of
chunks can take minutes. Doing that inside a request handler would block the event loop
and time out the client, so ingestion is fully asynchronous.

```
POST /documents  ──▶  enqueue Celery task  ──▶  202 Accepted + job_id
                             │
                             ▼
                    parse → chunk → embed → write rows (tenant_id, role_level)
```

- **Async task queue** — Celery workers with Redis as the broker. Workers scale
  independently of the API. Acknowledgement is late, so a worker killed mid-document
  returns the job to the queue; the content hash makes the redelivery a no-op rather than a
  duplicate.
- **Chunker** — splits unstructured files into semantically coherent chunks. Chunk
  boundaries follow document structure (headings, paragraphs) rather than a fixed
  character count, because a chunk cut mid-argument retrieves poorly. Each chunk repeats
  its section heading and a little of the previous chunk's tail, so a chunk retrieved alone
  still says what it is about and a fact straddling a boundary is still findable.
- **Embedder** — `text-embedding-3-small`, batched to reduce API calls. Transient failures
  (rate limits, 5xx) retry with backoff; permanent ones (an unreadable file, a rejected
  key) fail the job immediately instead of burning quota.

Embedding happens before the write transaction opens. Holding a transaction across a call
to a third-party API would pin a pooled connection for the duration of the slowest,
least reliable step in the pipeline.

The write is then a single transaction covering the document and all of its chunks. A
partially embedded document must never become half-searchable, which to a user looks like
the system quietly losing part of a file.

Every written chunk carries the `tenant_id` and `role_level` inherited from the upload
request. Metadata is assigned at ingestion time, never inferred at query time.

## 3. Secure storage and vector database

PostgreSQL with `pgvector` stores relational data, chunk metadata, and embeddings in one
ACID database. HNSW indexes make approximate nearest-neighbour search fast at scale;
`pg_trgm` supports the keyword half of hybrid search.

Row-Level Security policies filter rows against the session's principal, so a query for
similar vectors physically cannot return a chunk from another tenant or above the user's
role level. Full detail and policy definitions are in `docs/data-model.md`.

## 4. AI orchestration and tool agent

The agent (`app/agent/`) turns a user question into an answer:

1. Interpret intent from the conversation.
2. Call tools — hybrid search over the corpus, and in future internal APIs for live data such
   as ticket status or inventory.
3. Inject the retrieved chunks into the next prompt as grounded context, numbered so the
   model can cite them.
4. Stream the completion to the client.

Tools execute with the caller's identity, so the agent inherits the user's permissions
rather than holding privileges of its own. An agent that could read everything would make
RLS pointless. The tool schema exposes only a query and a limit; there is no tenant
parameter for the model to fill in.

The loop is bounded by `AGENT_MAX_STEPS`, and the orchestrator yields typed events rather
than a finished string, so `POST /v1/chat/stream` can forward tokens as they arrive while
`POST /v1/chat` folds the same generator for non-streaming clients. Database connections are
acquired inside a tool call and released before the next completion request, so a long
generation never pins one.

Responses carry a `grounded` flag, false when no search returned anything, so a caller can
tell a corpus-backed answer from one the model produced on its own.

## End-to-end query path

```
client ──▶ FastAPI (authn, authz, rate limit)
              │  binds principal to DB session
              ▼
         agent decides: needs context?
              │
              ▼
         hybrid search in PostgreSQL  ── RLS filters rows ──┐
              │                                            │
              ▼                                            │
         prompt assembled with permitted chunks ◀───────────┘
              │
              ▼
         LLM streams tokens ──▶ SSE / WebSocket ──▶ client
```
