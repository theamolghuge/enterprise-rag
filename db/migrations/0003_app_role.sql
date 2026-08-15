-- The connection pool authenticates as rag_app. It deliberately does NOT own the
-- tables and is not a superuser: owners and superusers bypass RLS, which would make
-- every policy in 0004 decorative. Password is set by scripts/migrate.py from the
-- APP_DB_PASSWORD environment variable.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_app') THEN
        CREATE ROLE rag_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE rag TO rag_app;
GRANT USAGE ON SCHEMA public TO rag_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents, chunks TO rag_app;
