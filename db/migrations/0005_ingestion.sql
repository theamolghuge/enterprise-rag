-- Idempotency for an at-least-once queue: Celery can deliver the same task twice, and a
-- user can upload the same file twice. The unique index makes a repeat ingestion a no-op
-- instead of a duplicate corpus entry. The column stays nullable because NULLs never
-- conflict in a Postgres unique index, which keeps hand-inserted rows legal.
ALTER TABLE documents ADD COLUMN content_sha256 bytea;
CREATE UNIQUE INDEX documents_tenant_content_sha
    ON documents (tenant_id, content_sha256);

CREATE TABLE ingestion_jobs (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid        NOT NULL,
    role_level   int         NOT NULL CHECK (role_level >= 0),
    requested_by uuid        NOT NULL,
    title        text        NOT NULL,
    source_uri   text        NOT NULL,
    status       text        NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'succeeded', 'failed')),
    document_id  uuid        REFERENCES documents(id) ON DELETE SET NULL,
    chunk_count  int,
    attempts     int         NOT NULL DEFAULT 0,
    error        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ingestion_jobs_tenant_status ON ingestion_jobs (tenant_id, status);

GRANT SELECT, INSERT, UPDATE, DELETE ON ingestion_jobs TO rag_app;

-- Job rows carry the same tenant/role metadata as documents, so a user cannot watch or
-- tamper with another tenant's ingestion.
ALTER TABLE ingestion_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_jobs FORCE ROW LEVEL SECURITY;

CREATE POLICY ingestion_jobs_tenant_role_isolation ON ingestion_jobs
    FOR ALL
    USING (
        tenant_id = app.current_tenant()
        AND role_level <= app.current_role_level()
    )
    WITH CHECK (
        tenant_id = app.current_tenant()
        AND role_level <= app.current_role_level()
    );
