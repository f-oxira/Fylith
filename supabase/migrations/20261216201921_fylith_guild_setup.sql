-- Durable, minimal server enrollment used by the first real serverless setup command.
-- Keep all tenant state in fylith; expose only constrained RPCs through public.

CREATE TABLE IF NOT EXISTS fylith.guild_installations (
    guild_id text PRIMARY KEY CHECK (guild_id ~ '^[0-9]{1,24}$'),
    first_configured_at timestamptz NOT NULL DEFAULT now(),
    last_setup_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE fylith.guild_installations ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE fylith.guild_installations FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.fylith_setup_guild(p_guild_id text)
RETURNS timestamptz
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    configured_at timestamptz;
BEGIN
    INSERT INTO fylith.guild_installations (guild_id)
    VALUES (p_guild_id)
    ON CONFLICT (guild_id) DO UPDATE
        SET last_setup_at = now()
    RETURNING last_setup_at INTO configured_at;
    RETURN configured_at;
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_setup_guild(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_setup_guild(text) TO service_role;

CREATE OR REPLACE FUNCTION public.fylith_guild_is_setup(p_guild_id text)
RETURNS boolean
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM fylith.guild_installations
        WHERE guild_id = p_guild_id
    )
$$;
REVOKE ALL ON FUNCTION public.fylith_guild_is_setup(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_guild_is_setup(text) TO service_role;
