-- Row-Level Security: the only place tenant/role access control is enforced.
--
-- The principal arrives as transaction-local session settings that the API binds per
-- request (see scripts or docs/data-model.md). NULLIF guards the empty string so an
-- unset or blank setting yields NULL rather than a cast error, and a NULL predicate
-- filters every row -- the policies fail closed when the API forgets to bind.

CREATE SCHEMA IF NOT EXISTS app;
GRANT USAGE ON SCHEMA app TO rag_app;

CREATE OR REPLACE FUNCTION app.current_tenant() RETURNS uuid
    LANGUAGE sql STABLE PARALLEL SAFE
    AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid $$;

CREATE OR REPLACE FUNCTION app.current_role_level() RETURNS int
    LANGUAGE sql STABLE PARALLEL SAFE
    AS $$ SELECT NULLIF(current_setting('app.role_level', true), '')::int $$;

ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks    ENABLE ROW LEVEL SECURITY;

-- Backstop for the day the tables stop being owned by a superuser.
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE chunks    FORCE ROW LEVEL SECURITY;

-- USING governs what SELECT/UPDATE/DELETE can see; WITH CHECK governs what INSERT and
-- UPDATE may write. Using the same predicate for both means a caller cannot write a row
-- into another tenant, nor classify one above their own clearance and lose sight of it.
CREATE POLICY documents_tenant_role_isolation ON documents
    FOR ALL
    USING (
        tenant_id = app.current_tenant()
        AND role_level <= app.current_role_level()
    )
    WITH CHECK (
        tenant_id = app.current_tenant()
        AND role_level <= app.current_role_level()
    );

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
