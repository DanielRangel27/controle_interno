-- Manual Supabase SQL (DO NOT auto-apply from the app).
-- Review in the SQL Editor, then run once on the project.
-- Goal:
--   1) Create supabase_backups for offline backups (with RLS).
--   2) Enable RLS on legacy sync_snapshots (close public access).
-- Do NOT drop sync_snapshots in this step.

-- ---------------------------------------------------------------------------
-- 1) Offline backup table
-- ---------------------------------------------------------------------------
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

-- No policies for anon/authenticated: only the service/DB connection string
-- used by the server (bypasses RLS as table owner / privileged role) should
-- read/write. Adjust if you later use a restricted DB role.

-- ---------------------------------------------------------------------------
-- 2) Lock down legacy sync_snapshots (keep table; do not delete yet)
-- ---------------------------------------------------------------------------
ALTER TABLE IF EXISTS public.sync_snapshots ENABLE ROW LEVEL SECURITY;

-- Optional: revoke broad grants if they were given earlier (safe if absent).
REVOKE ALL ON TABLE public.sync_snapshots FROM anon, authenticated;
REVOKE ALL ON TABLE public.supabase_backups FROM anon, authenticated;

-- After applying, check Security Advisor: alert rls_disabled_in_public for
-- sync_snapshots should disappear. Rotate application passwords separately
-- (old snapshots may still contain password hashes until you purge them).
