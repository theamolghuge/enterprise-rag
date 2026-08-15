# Data model, Row-Level Security, and search

Everything lives in one PostgreSQL database. This document describes the schema that
`db/migrations/` actually creates; keep the two in step.

## Extensions

```sql
CREATE EXTENSION IF NOT EXISTS vector;   -- embeddings + HNSW
CREATE EXTENSION IF NOT EXISTS pg_trgm; -- trigram keyword search
```

## Tables

`documents` holds one row per ingested source file. `chunks` holds the retrievable units
with their embeddings. Splitting them keeps document-level metadata in one place and lets
a re-chunk replace children without losing provenance.

```sql
CREATE TABLE documents (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid        NOT NULL,
    role_level  int         NOT NULL,
    title       text        NOT NULL,
    source_uri  text,
    uploaded_by uuid        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE chunks (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid        NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tenant_id   uuid        NOT NULL,
    role_level  int         NOT NULL,
    ordinal     int         NOT NULL,
    content     text        NOT NULL,
    embedding   vector(1536) NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
```

`tenant_id` and `role_level` are duplicated onto `chunks` on purpose. Retrieval filters
must be evaluable without a join, otherwise the RLS predicate cannot be pushed down and
the vector index scan degrades.

`role_level` is an integer ladder where higher means more privileged, so a policy can
express "at or below my level" as a single comparison. `vector(1536)` matches
`text-embedding-3-small`; changing the embedding model means a new column and a backfill.

`documents.content_sha256` plus a unique index on `(tenant_id, content_sha256)` makes
ingestion idempotent. Celery delivers at least once, so the same document can arrive twice;
the constraint turns the second arrival into a no-op instead of a duplicate corpus entry.
Uniqueness is scoped to the tenant because two customers may legitimately hold the same
file. The column is nullable, which is safe because Postgres treats NULLs in a unique index
as distinct.

## Ingestion jobs

`ingestion_jobs` is the handle a client polls after an upload returns 202: `status`
(`pending`, `running`, `succeeded`, `failed`), `attempts`, `chunk_count`, `error`, and the
resulting `document_id`. It carries the same `tenant_id` and `role_level` as documents and
has the same policy, so a user cannot watch or tamper with another tenant's ingestion.

That policy does double duty. Because a worker cannot read a job row without a matching
bound principal, the claim step in `app/ingestion/jobs.py` doubles as an authorization
check: a task message naming the wrong tenant simply finds no job.

## Row-Level Security

The principal is bound to the session by the API before any query runs. RLS reads it from
session settings rather than from `current_user`, because all connections share one pooled
database role.

```sql
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks FORCE ROW LEVEL SECURITY;

CREATE POLICY chunks_tenant_role_isolation ON chunks
    FOR ALL
    USING (
        tenant_id = app.current_tenant()
        AND role_level <= app.current_role_level()
    )
    WITH CHECK (
        tenant_id = app.current_tenant()
        AND role_level <= app.current_role_level()
    );
```

An equivalent policy applies to `documents`. `FOR ALL` with the same predicate in both
clauses covers reads through `USING` and writes through `WITH CHECK`, so an ingestion
worker cannot write a chunk into a tenant it does not belong to, nor classify one above
its own clearance and immediately lose sight of it.

The `app.current_tenant()` and `app.current_role_level()` helpers wrap the session lookup
so the predicate stays readable and the empty-string case is handled in one place:

```sql
CREATE FUNCTION app.current_tenant() RETURNS uuid
    LANGUAGE sql STABLE PARALLEL SAFE
    AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$;
```

`NULLIF` matters: `current_setting(..., true)` returns NULL when unset, but an empty
string would raise a cast error instead of denying access. With the guard, an unset or
blank principal makes the predicate NULL, which filters every row — the policy fails
closed when the API forgets to bind.

Binding the principal, per request, on the connection that will serve it:

```python
async with pool.acquire() as conn:
    async with conn.transaction():
        await conn.execute(
            "SELECT set_config('app.tenant_id', $1, true),"
            "       set_config('app.role_level', $2, true)",
            str(principal.tenant_id), str(principal.role_level),
        )
        rows = await conn.fetch(RETRIEVAL_SQL, query_embedding, query_text, limit)
```

Two details are load-bearing. The third argument to `set_config` is `true`, meaning
local to the transaction, so the setting cannot leak to the next request that borrows the
same pooled connection. And the pooled role must not be a superuser or table owner, since
those bypass RLS entirely — use a dedicated application role, and consider `FORCE ROW
LEVEL SECURITY` as a backstop.

## Indexes

```sql
CREATE INDEX chunks_embedding_hnsw ON chunks
    USING hnsw (embedding vector_cosine_ops);

CREATE INDEX chunks_content_trgm ON chunks
    USING gin (content gin_trgm_ops);

CREATE INDEX chunks_tenant_role ON chunks (tenant_id, role_level);
```

## Hybrid search

Pure vector search misses exact identifiers (error codes, part numbers, policy names);
pure keyword search misses paraphrase. Retrieval runs both and fuses the rankings.

```sql
WITH semantic AS (
    SELECT id, content, document_id,
           1 - (embedding <=> $1) AS score,
           row_number() OVER (ORDER BY embedding <=> $1) AS rank
    FROM chunks
    ORDER BY embedding <=> $1
    LIMIT 50
),
keyword AS (
    SELECT id, content, document_id,
           word_similarity($2, content) AS score,
           row_number() OVER (ORDER BY word_similarity($2, content) DESC) AS rank
    FROM chunks
    WHERE $2 <% content
    LIMIT 50
)
SELECT COALESCE(s.id, k.id) AS id,
       COALESCE(s.content, k.content) AS content,
       COALESCE(1.0 / (60 + s.rank), 0) + COALESCE(1.0 / (60 + k.rank), 0) AS fused
FROM semantic s
FULL OUTER JOIN keyword k USING (id)
ORDER BY fused DESC
LIMIT $3;
```

This is reciprocal rank fusion; the constant 60 is the conventional starting value and
should be tuned against a real evaluation set.

Two operator choices matter. `<=>` is cosine distance and is the correct pairing for a
`vector_cosine_ops` index; `<->` is L2 distance, and using it against a cosine index
silently produces a sequential scan with the wrong ordering. On the keyword side, `<%`
(word similarity) is used rather than `%` (whole-string similarity), because a short query
compared against a whole chunk scores far below the `%` threshold — `<%` scores the query
against the best matching extent inside the chunk, which is what a search box needs. Both
are served by the `gin_trgm_ops` index.

RLS applies to both branches automatically, so neither the candidate pool nor the fused
result can contain a row the caller is not entitled to.
