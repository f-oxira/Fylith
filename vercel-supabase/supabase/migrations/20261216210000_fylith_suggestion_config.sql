-- Atomic suggestions destination configuration for serverless interactions.
CREATE OR REPLACE FUNCTION public.fylith_set_suggestion_channel(
    p_interaction_id text,
    p_guild_id text,
    p_actor_id text,
    p_member_role_ids text[],
    p_is_authorized boolean,
    p_channel_id text,
    p_kind text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_config jsonb;
    channels_config jsonb;
    saved_at timestamptz;
    inserted_count integer;
    is_manager boolean := false;
    config_key text;
BEGIN
    IF p_interaction_id IS NULL OR p_interaction_id !~ '^[0-9]{1,24}$'
       OR p_guild_id IS NULL OR p_guild_id !~ '^[0-9]{1,24}$'
       OR p_actor_id IS NULL OR p_actor_id !~ '^[0-9]{1,24}$'
       OR p_channel_id IS NULL OR p_channel_id !~ '^[0-9]{1,24}$'
       OR p_kind NOT IN ('public', 'review') THEN
        RAISE EXCEPTION 'invalid suggestions channel update';
    END IF;
    config_key := CASE p_kind WHEN 'public' THEN 'suggestions_channel_id' ELSE 'suggestions_review_channel_id' END;

    INSERT INTO fylith.interaction_receipts (interaction_id)
    VALUES (p_interaction_id)
    ON CONFLICT (interaction_id) DO NOTHING;
    GET DIAGNOSTICS inserted_count = ROW_COUNT;
    IF inserted_count <> 1 THEN RETURN jsonb_build_object('status', 'duplicate'); END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(p_guild_id, 0));
    SELECT config INTO current_config FROM fylith.guild_configurations WHERE guild_id = p_guild_id FOR UPDATE;
    current_config := COALESCE(current_config, '{}'::jsonb);
    SELECT EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(
            CASE WHEN jsonb_typeof(current_config #> '{roles,manager_role_ids}') = 'array'
                 THEN current_config #> '{roles,manager_role_ids}' ELSE '[]'::jsonb END
        ) configured(role_id)
        WHERE configured.role_id = ANY(COALESCE(p_member_role_ids, ARRAY[]::text[]))
    ) INTO is_manager;
    IF NOT COALESCE(p_is_authorized, false) AND NOT is_manager THEN
        RETURN jsonb_build_object('status', 'denied');
    END IF;

    channels_config := current_config->'channels';
    IF jsonb_typeof(channels_config) <> 'object' THEN channels_config := '{}'::jsonb; END IF;
    channels_config := channels_config || jsonb_build_object(config_key, p_channel_id);
    current_config := current_config || jsonb_build_object('channels', channels_config);
    INSERT INTO fylith.guild_configurations (guild_id, config, updated_at)
    VALUES (p_guild_id, current_config, now())
    ON CONFLICT (guild_id) DO UPDATE SET config = EXCLUDED.config, updated_at = EXCLUDED.updated_at
    RETURNING updated_at INTO saved_at;
    INSERT INTO fylith.config_audit (guild_id, actor_id, section) VALUES (p_guild_id, p_actor_id, 'channels');
    RETURN jsonb_build_object('status', 'updated', 'updated_at', saved_at);
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_set_suggestion_channel(text,text,text,text[],boolean,text,text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_set_suggestion_channel(text,text,text,text[],boolean,text,text) TO service_role;
