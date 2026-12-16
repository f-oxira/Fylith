-- Minimal durable idempotency ledger for the Vercel -> Supabase interaction path.
-- All data stays in the separately approved fylith schema. The public-schema
-- function is a narrow RPC bridge only; no table or private schema is exposed.

CREATE TABLE IF NOT EXISTS fylith.interaction_receipts (
    interaction_id text PRIMARY KEY
        CHECK (interaction_id ~ '^[0-9]{1,24}$'),
    accepted_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_fylith_interaction_receipts_accepted_at
    ON fylith.interaction_receipts (accepted_at);

ALTER TABLE fylith.interaction_receipts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE fylith.interaction_receipts FROM PUBLIC, anon, authenticated, service_role;

-- PostgREST already exposes public. Keep the FyLith schema private and expose
-- only this SECURITY DEFINER wrapper, restricted to the server-side service role.
CREATE OR REPLACE FUNCTION public.fylith_claim_interaction(p_interaction_id text)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    inserted_count integer;
BEGIN
    -- Retain recent IDs long enough to reject Discord retries/replays while
    -- pruning at most 250 expired rows per request.
    DELETE FROM fylith.interaction_receipts
    WHERE interaction_id IN (
        SELECT interaction_id
        FROM fylith.interaction_receipts
        WHERE accepted_at < now() - interval '10 minutes'
        ORDER BY accepted_at
        LIMIT 250
    );

    INSERT INTO fylith.interaction_receipts (interaction_id)
    VALUES (p_interaction_id)
    ON CONFLICT (interaction_id) DO NOTHING;
    GET DIAGNOSTICS inserted_count = ROW_COUNT;
    RETURN inserted_count = 1;
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_claim_interaction(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_claim_interaction(text) TO service_role;
