-- Server configuration snapshot used by the first legacy command ports.
-- Keep all tenant data in the private fylith schema; callers use narrow RPCs.

CREATE TABLE IF NOT EXISTS fylith.guild_configurations (
    guild_id text PRIMARY KEY CHECK (guild_id ~ '^[0-9]{1,24}$'),
    config jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(config) = 'object'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (pg_column_size(config) <= 65536)
);

ALTER TABLE fylith.guild_configurations ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE fylith.guild_configurations FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.fylith_get_guild_config(p_guild_id text)
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT COALESCE(
        (SELECT config FROM fylith.guild_configurations WHERE guild_id = p_guild_id),
        '{}'::jsonb
    )
$$;
REVOKE ALL ON FUNCTION public.fylith_get_guild_config(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_get_guild_config(text) TO service_role;

-- Used by subsequent configuration-command ports and controlled data import.
-- The interaction handler remains responsible for validating the actor's
-- authorization before invoking this restricted service_role-only RPC.
CREATE OR REPLACE FUNCTION public.fylith_put_guild_config(p_guild_id text, p_config jsonb)
RETURNS timestamptz
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    saved_at timestamptz;
BEGIN
    IF p_guild_id !~ '^[0-9]{1,24}$'
       OR p_config IS NULL
       OR jsonb_typeof(p_config) <> 'object'
       OR pg_column_size(p_config) > 65536 THEN
        RAISE EXCEPTION 'invalid guild config';
    END IF;

    INSERT INTO fylith.guild_configurations (guild_id, config, updated_at)
    VALUES (p_guild_id, p_config, now())
    ON CONFLICT (guild_id) DO UPDATE
       SET config = EXCLUDED.config, updated_at = EXCLUDED.updated_at
    RETURNING updated_at INTO saved_at;
    RETURN saved_at;
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_put_guild_config(text, jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_put_guild_config(text, jsonb) TO service_role;
