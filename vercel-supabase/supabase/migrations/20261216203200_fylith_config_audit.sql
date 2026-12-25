-- Audited, atomic configuration resets used by the serverless /config reset port.
CREATE TABLE IF NOT EXISTS fylith.config_audit (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    guild_id text NOT NULL CHECK (guild_id ~ '^[0-9]{1,24}$'),
    actor_id text NOT NULL CHECK (actor_id ~ '^[0-9]{1,24}$'),
    section text NOT NULL CHECK (section IN ('all','tickets','giveaways','roles','channels','logs','blacklists')),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE fylith.config_audit ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE fylith.config_audit FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.fylith_reset_guild_config(
    p_interaction_id text,
    p_guild_id text,
    p_actor_id text,
    p_section text,
    p_member_role_ids text[],
    p_is_admin boolean
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    saved_at timestamptz;
    current_config jsonb;
    manager_roles jsonb;
    inserted_count integer;
    is_manager boolean := false;
    defaults jsonb := jsonb_build_object(
        'roles', jsonb_build_object(
            'staff_team_role_ids', '[]'::jsonb,
            'high_staff_role_ids', '[]'::jsonb,
            'manager_role_ids', '[]'::jsonb,
            'ticket_manager_role_ids', '[]'::jsonb,
            'ticket_close_role_ids', '[]'::jsonb,
            'staff_report_access_role_ids', '[]'::jsonb,
            'giveaway_creator_role_ids', '[]'::jsonb,
            'giveaway_manager_role_ids', '[]'::jsonb,
            'giveaway_reroll_role_ids', '[]'::jsonb,
            'giveaway_end_role_ids', '[]'::jsonb,
            'giveaway_blacklist_manager_role_ids', '[]'::jsonb,
            'ticket_blacklist_manager_role_ids', '[]'::jsonb
        ),
        'channels', jsonb_build_object(
            'general_panel_channel_id', 'null'::jsonb,
            'staff_panel_channel_id', 'null'::jsonb,
            'transcript_channel_id', 'null'::jsonb,
            'ticket_log_channel_id', 'null'::jsonb,
            'ticket_created_log_channel_id', 'null'::jsonb,
            'giveaway_announcement_channel_id', 'null'::jsonb,
            'giveaway_log_channel_id', 'null'::jsonb,
            'winner_ticket_log_channel_id', 'null'::jsonb,
            'winner_ticket_category_id', 'null'::jsonb,
            'general_ticket_category_id', 'null'::jsonb,
            'reopen_ticket_category_id', 'null'::jsonb,
            'staff_report_category_id', 'null'::jsonb,
            'ticket_move_category_ids', '[]'::jsonb,
            'handover_category_ids', '[]'::jsonb,
            'suggestions_channel_id', 'null'::jsonb,
            'suggestions_review_channel_id', 'null'::jsonb
        ),
        'tickets', jsonb_build_object(
            'max_tickets_per_user', 1,
            'ticket_name_format', '"{user_name}"'::jsonb,
            'auto_transcript', true,
            'auto_transcript_dm', true,
            'delete_on_close', false,
            'ping_staff_team', true,
            'ping_high_staff', true,
            'ping_manager_on_report', true,
            'panel_message_general', 'null'::jsonb,
            'panel_message_staff', 'null'::jsonb
        ),
        'giveaways', jsonb_build_object(
            'default_duration_seconds', 86400,
            'default_winner_count', 1,
            'auto_winner_tickets', true,
            'winner_notify', true,
            'host_notify', true,
            'entry_requirement', 'null'::jsonb
        ),
        'logs', jsonb_build_object(
            'channel_id', 'null'::jsonb,
            'enabled', jsonb_build_object(
                'ticket_created', true,
                'ticket_closed', true,
                'transcript_generated', true,
                'transcript_delivered', true,
                'giveaway_created', true,
                'giveaway_completed', true,
                'giveaway_rerolled', true,
                'winner_ticket_created', true,
                'blacklist_added', true,
                'blacklist_removed', true,
                'config_changed', true,
                'permission_changed', true
            )
        ),
        'blacklists', jsonb_build_object(
            'reason_mandatory', true,
            'log_actions', true,
            'log_channel_id', 'null'::jsonb
        )
    );
BEGIN
    IF p_interaction_id !~ '^[0-9]{1,24}$'
       OR p_guild_id !~ '^[0-9]{1,24}$'
       OR p_actor_id !~ '^[0-9]{1,24}$'
       OR p_section NOT IN ('all','tickets','giveaways','roles','channels','logs','blacklists')
       OR COALESCE(array_length(p_member_role_ids, 1), 0) > 250
       OR EXISTS (SELECT 1 FROM unnest(COALESCE(p_member_role_ids, ARRAY[]::text[])) role_id WHERE role_id !~ '^[0-9]{1,24}$') THEN
        RAISE EXCEPTION 'invalid configuration reset';
    END IF;

    INSERT INTO fylith.interaction_receipts (interaction_id)
    VALUES (p_interaction_id)
    ON CONFLICT (interaction_id) DO NOTHING;
    GET DIAGNOSTICS inserted_count = ROW_COUNT;
    IF inserted_count <> 1 THEN
        RETURN jsonb_build_object('status', 'duplicate');
    END IF;

    -- Serialize resets per guild and authorize against the currently stored
    -- Manager role before changing anything.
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

    IF p_section = 'all' THEN
        current_config := current_config
            || jsonb_build_object('tickets', defaults->'tickets')
            || jsonb_build_object('giveaways', defaults->'giveaways')
            || jsonb_build_object('roles', defaults->'roles')
            || jsonb_build_object('channels', defaults->'channels')
            || jsonb_build_object('logs', defaults->'logs')
            || jsonb_build_object('blacklists', defaults->'blacklists');
    ELSE
        current_config := current_config || jsonb_build_object(p_section, defaults->p_section);
    END IF;

    INSERT INTO fylith.guild_configurations (guild_id, config, updated_at)
    VALUES (p_guild_id, current_config, now())
    ON CONFLICT (guild_id) DO UPDATE
       SET config = EXCLUDED.config, updated_at = EXCLUDED.updated_at
    RETURNING updated_at INTO saved_at;

    INSERT INTO fylith.config_audit (guild_id, actor_id, section)
    VALUES (p_guild_id, p_actor_id, p_section);
    RETURN jsonb_build_object('status', 'reset', 'updated_at', saved_at);
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_reset_guild_config(text,text,text,text,text[],boolean) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_reset_guild_config(text,text,text,text,text[],boolean) TO service_role;
