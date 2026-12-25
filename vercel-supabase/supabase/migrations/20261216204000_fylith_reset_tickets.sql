-- Ticket configuration reset without duplicating static ticket panels.
-- The Gateway implementation resets the ticket message IDs and immediately
-- edits/recreates the same static panel. This RPC keeps valid panel IDs while
-- resetting user-facing ticket settings, so existing panels remain usable.
CREATE OR REPLACE FUNCTION public.fylith_reset_ticket_config(
    p_interaction_id text,
    p_guild_id text,
    p_actor_id text,
    p_member_role_ids text[],
    p_is_admin boolean
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_config jsonb;
    ticket_settings jsonb;
    manager_roles jsonb;
    inserted_count integer;
    is_manager boolean := false;
    saved_at timestamptz;
    default_tickets jsonb := '{
        "max_tickets_per_user": 1,
        "ticket_name_format": "{user_name}",
        "auto_transcript": true,
        "auto_transcript_dm": true,
        "delete_on_close": false,
        "ping_staff_team": true,
        "ping_high_staff": true,
        "ping_manager_on_report": true,
        "panel_message_general": null,
        "panel_message_staff": null
    }'::jsonb;
BEGIN
    IF p_interaction_id !~ '^[0-9]{1,24}$'
       OR p_guild_id !~ '^[0-9]{1,24}$'
       OR p_actor_id !~ '^[0-9]{1,24}$'
       OR COALESCE(array_length(p_member_role_ids, 1), 0) > 250
       OR EXISTS (SELECT 1 FROM unnest(COALESCE(p_member_role_ids, ARRAY[]::text[])) role_id WHERE role_id !~ '^[0-9]{1,24}$') THEN
        RAISE EXCEPTION 'invalid ticket configuration reset';
    END IF;

    INSERT INTO fylith.interaction_receipts (interaction_id)
    VALUES (p_interaction_id)
    ON CONFLICT (interaction_id) DO NOTHING;
    GET DIAGNOSTICS inserted_count = ROW_COUNT;
    IF inserted_count <> 1 THEN
        RETURN jsonb_build_object('status', 'duplicate');
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(p_guild_id, 0));
    SELECT config INTO current_config
      FROM fylith.guild_configurations
     WHERE guild_id = p_guild_id
     FOR UPDATE;
    current_config := COALESCE(current_config, '{}'::jsonb);
    manager_roles := current_config #> '{roles,manager_role_ids}';
    IF jsonb_typeof(manager_roles) <> 'array' THEN
        manager_roles := '[]'::jsonb;
    END IF;
    SELECT EXISTS (
        SELECT 1
          FROM jsonb_array_elements_text(manager_roles) AS configured(role_id)
         WHERE configured.role_id = ANY(COALESCE(p_member_role_ids, ARRAY[]::text[]))
    ) INTO is_manager;
    IF NOT COALESCE(p_is_admin, false) AND NOT is_manager THEN
        RETURN jsonb_build_object('status', 'denied');
    END IF;

    ticket_settings := current_config->'tickets';
    IF jsonb_typeof(ticket_settings) <> 'object' THEN
        ticket_settings := '{}'::jsonb;
    END IF;
    default_tickets := default_tickets || jsonb_build_object(
        'panel_message_general', COALESCE(ticket_settings->'panel_message_general', 'null'::jsonb),
        'panel_message_staff', COALESCE(ticket_settings->'panel_message_staff', 'null'::jsonb)
    );
    current_config := current_config || jsonb_build_object('tickets', default_tickets);

    INSERT INTO fylith.guild_configurations (guild_id, config, updated_at)
    VALUES (p_guild_id, current_config, now())
    ON CONFLICT (guild_id) DO UPDATE
       SET config = EXCLUDED.config, updated_at = EXCLUDED.updated_at
    RETURNING updated_at INTO saved_at;

    INSERT INTO fylith.config_audit (guild_id, actor_id, section)
    VALUES (p_guild_id, p_actor_id, 'tickets');
    RETURN jsonb_build_object('status', 'reset', 'updated_at', saved_at);
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_reset_ticket_config(text,text,text,text[],boolean) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_reset_ticket_config(text,text,text,text[],boolean) TO service_role;
