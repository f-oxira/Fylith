-- Tenant-isolated ticket and giveaway blacklists for the serverless command port.
CREATE TABLE IF NOT EXISTS fylith.blacklist_entries (
    guild_id text NOT NULL CHECK (guild_id ~ '^[0-9]{1,24}$'),
    scope text NOT NULL CHECK (scope IN ('ticket', 'giveaway')),
    subject_type text NOT NULL CHECK (subject_type IN ('user', 'role')),
    subject_id text NOT NULL CHECK (subject_id ~ '^[0-9]{1,24}$'),
    reason text,
    actor_id text NOT NULL CHECK (actor_id ~ '^[0-9]{1,24}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, scope, subject_type, subject_id),
    CHECK (reason IS NULL OR length(reason) <= 1000)
);
ALTER TABLE fylith.blacklist_entries ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE fylith.blacklist_entries FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.fylith_update_blacklist(
    p_interaction_id text,
    p_guild_id text,
    p_actor_id text,
    p_is_authorized boolean,
    p_scope text,
    p_subject_type text,
    p_subject_id text,
    p_action text,
    p_reason text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_config jsonb;
    inserted_count integer;
    reason_required boolean := true;
    changed_count integer := 0;
BEGIN
    IF p_interaction_id IS NULL OR p_interaction_id !~ '^[0-9]{1,24}$'
       OR p_guild_id IS NULL OR p_guild_id !~ '^[0-9]{1,24}$'
       OR p_actor_id IS NULL OR p_actor_id !~ '^[0-9]{1,24}$'
       OR p_scope IS NULL OR p_scope NOT IN ('ticket', 'giveaway')
       OR p_subject_type IS NULL OR p_subject_type NOT IN ('user', 'role')
       OR p_subject_id IS NULL OR p_subject_id !~ '^[0-9]{1,24}$'
       OR p_action IS NULL OR p_action NOT IN ('add', 'remove')
       OR p_reason IS NOT NULL AND length(p_reason) > 1000 THEN
        RAISE EXCEPTION 'invalid blacklist update';
    END IF;

    INSERT INTO fylith.interaction_receipts (interaction_id)
    VALUES (p_interaction_id)
    ON CONFLICT (interaction_id) DO NOTHING;
    GET DIAGNOSTICS inserted_count = ROW_COUNT;
    IF inserted_count <> 1 THEN RETURN jsonb_build_object('status', 'duplicate'); END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(p_guild_id, 0));
    SELECT config INTO current_config FROM fylith.guild_configurations WHERE guild_id = p_guild_id FOR UPDATE;
    reason_required := COALESCE((current_config #>> '{blacklists,reason_mandatory}')::boolean, true);
    IF NOT COALESCE(p_is_authorized, false) THEN RETURN jsonb_build_object('status', 'denied'); END IF;
    IF p_action = 'add' AND reason_required AND NULLIF(btrim(p_reason), '') IS NULL THEN
        RETURN jsonb_build_object('status', 'reason_required');
    END IF;

    IF p_action = 'add' THEN
        INSERT INTO fylith.blacklist_entries (guild_id, scope, subject_type, subject_id, reason, actor_id, created_at)
        VALUES (p_guild_id, p_scope, p_subject_type, p_subject_id, NULLIF(btrim(p_reason), ''), p_actor_id, now())
        ON CONFLICT (guild_id, scope, subject_type, subject_id) DO UPDATE
           SET reason = EXCLUDED.reason, actor_id = EXCLUDED.actor_id, created_at = EXCLUDED.created_at;
        changed_count := 1;
    ELSE
        DELETE FROM fylith.blacklist_entries
         WHERE guild_id = p_guild_id AND scope = p_scope
           AND subject_type = p_subject_type AND subject_id = p_subject_id;
        GET DIAGNOSTICS changed_count = ROW_COUNT;
    END IF;

    IF changed_count > 0 THEN
        INSERT INTO fylith.config_audit (guild_id, actor_id, section) VALUES (p_guild_id, p_actor_id, 'blacklists');
    END IF;
    RETURN jsonb_build_object('status', CASE WHEN changed_count > 0 THEN 'updated' ELSE 'unchanged' END);
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_update_blacklist(text,text,text,boolean,text,text,text,text,text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_update_blacklist(text,text,text,boolean,text,text,text,text,text) TO service_role;

CREATE OR REPLACE FUNCTION public.fylith_get_blacklist(
    p_guild_id text,
    p_scope text,
    p_user_id text,
    p_role_ids text[],
    p_is_authorized boolean
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    entries jsonb;
    user_entry jsonb;
    matching_roles jsonb;
BEGIN
    IF p_guild_id IS NULL OR p_guild_id !~ '^[0-9]{1,24}$'
       OR p_scope IS NULL OR p_scope NOT IN ('ticket', 'giveaway')
       OR p_user_id IS NOT NULL AND p_user_id !~ '^[0-9]{1,24}$'
       OR COALESCE(array_length(p_role_ids, 1), 0) > 250
       OR EXISTS (SELECT 1 FROM unnest(COALESCE(p_role_ids, ARRAY[]::text[])) role_id WHERE role_id !~ '^[0-9]{1,24}$') THEN
        RAISE EXCEPTION 'invalid blacklist read';
    END IF;
    IF NOT COALESCE(p_is_authorized, false) THEN RETURN jsonb_build_object('status', 'denied'); END IF;
    SELECT COALESCE(jsonb_agg(jsonb_build_object('subject_type', subject_type, 'subject_id', subject_id, 'reason', reason, 'actor_id', actor_id, 'created_at', created_at) ORDER BY created_at DESC), '[]'::jsonb)
      INTO entries FROM (
        SELECT * FROM fylith.blacklist_entries WHERE guild_id = p_guild_id AND scope = p_scope ORDER BY created_at DESC LIMIT 100
      ) recent;
    SELECT COALESCE(jsonb_agg(jsonb_build_object('subject_id', subject_id, 'reason', reason, 'actor_id', actor_id, 'created_at', created_at)), '[]'::jsonb)
      INTO user_entry FROM fylith.blacklist_entries
     WHERE guild_id = p_guild_id AND scope = p_scope AND subject_type = 'user' AND subject_id = p_user_id;
    SELECT COALESCE(jsonb_agg(jsonb_build_object('subject_id', subject_id, 'reason', reason, 'actor_id', actor_id, 'created_at', created_at)), '[]'::jsonb)
      INTO matching_roles FROM fylith.blacklist_entries
     WHERE guild_id = p_guild_id AND scope = p_scope AND subject_type = 'role'
       AND subject_id = ANY(COALESCE(p_role_ids, ARRAY[]::text[]));
    RETURN jsonb_build_object('status', 'ok', 'entries', entries, 'user', user_entry, 'matching_roles', matching_roles);
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_get_blacklist(text,text,text,text[],boolean) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_get_blacklist(text,text,text,text[],boolean) TO service_role;
