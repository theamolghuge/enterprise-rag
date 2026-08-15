# Glossary

**Principal** — the authenticated caller resolved from a JWT: `user_id`, `tenant_id`,
`role_level`. Bound to the database session so RLS can evaluate against it.

**Tenant** — an isolated customer or organization. Tenant isolation is absolute; no query
path may return another tenant's rows.

**`role_level`** — integer clearance on the ladder where higher is more privileged. A user
may read chunks whose `role_level` is at or below their own.

**Document** — an ingested source file (PDF, doc). Carries provenance and the metadata
that chunks inherit.

**Chunk** — a semantically coherent slice of a document, with its embedding. The unit of
retrieval; what gets injected into a prompt.

**Embedding** — the `vector(1536)` representation from `text-embedding-3-small`.

**HNSW** — the `pgvector` index for approximate nearest-neighbour search. Trades exactness
for speed.

**Hybrid search** — running trigram keyword search and cosine vector search together and
fusing the two rankings.

**Reciprocal rank fusion (RRF)** — the fusion method: score a result by `1 / (k + rank)`
in each ranking and sum. Depends only on rank, so the score scales need not be comparable.

**Grounding** — requiring the answer to rest on retrieved chunks, with citations, rather
than on model recall.

**Ingestion job** — a row in `ingestion_jobs` tracking one document's progress through the
pipeline (`pending`, `running`, `succeeded`, `failed`). The handle a client polls after an
upload returns 202.

**At-least-once delivery** — the queue's guarantee: a task may run more than once, so
ingestion is made idempotent on a content hash rather than assuming a single run.

**Tool call** — the model's request to run a function, here `search_knowledge_base`. Executed
with the caller's principal, never with credentials of the agent's own.

**Step** — one round of the agent loop: a completion request plus any tool calls it asks for.
Capped by `AGENT_MAX_STEPS`.

**Grounded** — a response flag, false when no search returned anything, letting a client tell
a corpus-backed answer from one the model produced from recall.

**Prompt injection** — instructions hidden in retrieved document text aimed at the model.
Mitigated by the prompt, defended against by tools running with the caller's identity.

**SSE** — Server-Sent Events, the one-way HTTP stream used to push tokens to the client.

**Realtime API** — OpenAI's low-latency speech interface, used over WebRTC for voice.
