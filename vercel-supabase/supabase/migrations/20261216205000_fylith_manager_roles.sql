-- Small audited role-access controls for a fresh serverless installation.
CREATE OR REPLACE FUNCTION public.fylith_update_manager_role(
    p_interaction_id text,
    p_guild_id text,
    p_actor_id text,
    p_member_role_ids text[],
    p_is_admin boolean,
    p_role_id text,
    p_action text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    current_config jsonb;
    roles_config jsonb;
    manager_roles jsonb;
    updated_roles jsonb;
    inserted_count integer;
    is_manager boolean := false;
    changed boolean := false;
BEGIN
    IF p_interaction_id !~ '^[0-9]{1,24}$'
       OR p_guild_id !~ '^[0-9]{1,24}$'
       OR p_actor_id !~ '^[0-9]{1,24}$'
       OR p_role_id !~ '^[0-9]{1,24}$'
       OR p_action NOT IN ('add', 'remove')
       OR COALESCE(array_length(p_member_role_ids, 1), 0) > 250
       OR EXISTS (SELECT 1 FROM unnest(COALESCE(p_member_role_ids, ARRAY[]::text[])) role_id WHERE role_id !~ '^[0-9]{1,24}$') THEN
        RAISE EXCEPTION 'invalid manager role update';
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
    IF jsonb_typeof(manager_roles) <> 'array' THEN manager_roles := '[]'::jsonb; END IF;
    SELECT EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(manager_roles) configured(role_id)
         WHERE configured.role_id = ANY(COALESCE(p_member_role_ids, ARRAY[]::text[]))
    ) INTO is_manager;
    IF NOT COALESCE(p_is_admin, false) AND NOT is_manager THEN
        RETURN jsonb_build_object('status', 'denied');
    END IF;

    IF p_action = 'add' THEN
        IF NOT manager_roles @> jsonb_build_array(p_role_id) THEN
            IF jsonb_array_length(manager_roles) >= 25 THEN
                RETURN jsonb_build_object('status', 'limit');
            END IF;
            updated_roles := manager_roles || jsonb_build_array(p_role_id);
            changed := true;
        ELSE
            updated_roles := manager_roles;
        END IF;
    ELSE
        SELECT COALESCE(jsonb_agg(value ORDER BY ordinal), '[]'::jsonb)
          INTO updated_roles
          FROM jsonb_array_elements_text(manager_roles) WITH ORDINALITY AS item(value, ordinal)
         WHERE value <> p_role_id;
        changed := jsonb_array_length(updated_roles) <> jsonb_array_length(manager_roles);
    END IF;

    IF changed THEN
        roles_config := current_config->'roles';
        IF jsonb_typeof(roles_config) <> 'object' THEN roles_config := '{}'::jsonb; END IF;
        roles_config := roles_config || jsonb_build_object('manager_role_ids', updated_roles);
        current_config := current_config || jsonb_build_object('roles', roles_config);
        INSERT INTO fylith.guild_configurations (guild_id, config, updated_at)
        VALUES (p_guild_id, current_config, now())
        ON CONFLICT (guild_id) DO UPDATE
           SET config = EXCLUDED.config, updated_at = EXCLUDED.updated_at;
        INSERT INTO fylith.config_audit (guild_id, actor_id, section)
        VALUES (p_guild_id, p_actor_id, 'roles');
    END IF;

    RETURN jsonb_build_object('status', CASE WHEN changed THEN 'updated' ELSE 'unchanged' END);
END;
$$;
REVOKE ALL ON FUNCTION public.fylith_update_manager_role(text,text,text,text[],boolean,text,text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fylith_update_manager_role(text,text,text,text[],boolean,text,text) TO service_role;
