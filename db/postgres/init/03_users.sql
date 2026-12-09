-- Read-only account for answering user questions (Phases 2-7)
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'datasentinel_ro') THEN
        CREATE ROLE datasentinel_ro WITH LOGIN PASSWORD 'datasentinel_ro_pass';
    END IF;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE datasentinel TO datasentinel_ro;
GRANT USAGE ON SCHEMA public TO datasentinel_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO datasentinel_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO datasentinel_ro;

-- Separate write account dedicated to loading vector embeddings (Phase 4)
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'datasentinel_embed') THEN
        CREATE ROLE datasentinel_embed WITH LOGIN PASSWORD 'datasentinel_embed_pass';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE datasentinel TO datasentinel_embed;
GRANT USAGE, CREATE ON SCHEMA public TO datasentinel_embed;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO datasentinel_embed;
