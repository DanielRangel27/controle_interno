-- Manual Supabase SQL (DO NOT auto-apply from the app).
-- Review in the SQL Editor, then run once on the project.
-- Goal:
--   1) Create supabase_backups for offline backups (with RLS).
--   2) Enable RLS on legacy sync_snapshots and every sync_* table.
-- Do NOT drop legacy sync tables in this step.
BEGIN;

CREATE TABLE IF NOT EXISTS public.supabase_backups (
    id bigserial PRIMARY KEY,
    node_id text NOT NULL,
    data jsonb NOT NULL,
    hash text NOT NULL,
    record_count integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS supabase_backups_created_at_idx
    ON public.supabase_backups (created_at DESC);

ALTER TABLE public.supabase_backups ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public.sync_snapshots ENABLE ROW LEVEL SECURITY;

-- No policies for anon/authenticated: only the privileged DB connection
-- used by the server should read/write these tables.
REVOKE ALL ON TABLE public.supabase_backups FROM PUBLIC, anon, authenticated;
REVOKE ALL ON SEQUENCE public.supabase_backups_id_seq FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE public.sync_snapshots FROM PUBLIC, anon, authenticated;

DO $$
DECLARE
    item record;
BEGIN
    FOR item IN
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = 'public'
          AND tablename LIKE 'sync\_%' ESCAPE '\'
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', item.tablename);
        EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC, anon, authenticated', item.tablename);
    END LOOP;

    FOR item IN
        SELECT sequencename
        FROM pg_sequences
        WHERE schemaname = 'public'
          AND sequencename LIKE 'sync\_%' ESCAPE '\'
    LOOP
        EXECUTE format('REVOKE ALL ON SEQUENCE public.%I FROM PUBLIC, anon, authenticated', item.sequencename);
    END LOOP;
END $$;

COMMIT;

-- After applying, check Security Advisor: rls_disabled_in_public alerts for
-- sync_snapshots and sync_* should disappear.
