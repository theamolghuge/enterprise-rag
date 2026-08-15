CREATE TABLE documents (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid        NOT NULL,
    role_level  int         NOT NULL CHECK (role_level >= 0),
    title       text        NOT NULL,
    source_uri  text,
    uploaded_by uuid        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- tenant_id and role_level are duplicated from documents onto chunks so the RLS
-- predicate is evaluable without a join and can be pushed into the index scan.
CREATE TABLE chunks (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid         NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tenant_id   uuid         NOT NULL,
    role_level  int          NOT NULL CHECK (role_level >= 0),
    ordinal     int          NOT NULL,
    content     text         NOT NULL,
    embedding   vector(1536) NOT NULL,
    created_at  timestamptz  NOT NULL DEFAULT now(),
    UNIQUE (document_id, ordinal)
);

CREATE INDEX chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_content_trgm   ON chunks USING gin (content gin_trgm_ops);
CREATE INDEX chunks_tenant_role    ON chunks (tenant_id, role_level);
CREATE INDEX documents_tenant_role ON documents (tenant_id, role_level);
