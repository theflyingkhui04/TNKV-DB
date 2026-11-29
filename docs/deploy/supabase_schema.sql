CREATE TABLE IF NOT EXISTS public.collections (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('readonly', 'active')),
    is_seed BOOLEAN NOT NULL DEFAULT FALSE,
    total_documents INTEGER NOT NULL DEFAULT 0,
    vocabulary_size INTEGER NOT NULL DEFAULT 0,
    storage_bytes BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_accessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_collections_cleanup
    ON public.collections (is_seed, last_accessed_at)
    WHERE is_seed = FALSE;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.collections TO service_role;
