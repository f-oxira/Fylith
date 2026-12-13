"""Durable state for the private staff onboarding workflow (work in progress)."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS staff_onboarding_settings (
 guild_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
 baseline_ready INTEGER NOT NULL DEFAULT 0,
 panel_channel_id TEXT, announcement_channel_id TEXT, audit_channel_id TEXT,
 announcements_enabled INTEGER NOT NULL DEFAULT 0, archive_on_remove INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS staff_onboarding_roles (
 guild_id TEXT NOT NULL, role_id TEXT NOT NULL, emoji TEXT NOT NULL DEFAULT '',
 notebook_category_id TEXT NOT NULL, notebook_template TEXT NOT NULL DEFAULT '{emoji}-{username}-notebook',
 senior_role_id TEXT, welcome TEXT NOT NULL DEFAULT '', guide TEXT NOT NULL DEFAULT '',
 rules TEXT NOT NULL DEFAULT '', training TEXT NOT NULL DEFAULT '', responsibilities TEXT NOT NULL DEFAULT '',
 support TEXT NOT NULL DEFAULT '', completion_role_ids TEXT NOT NULL DEFAULT '[]',
 PRIMARY KEY(guild_id,role_id)
);
CREATE TABLE IF NOT EXISTS staff_onboarding_members (
 guild_id TEXT NOT NULL, user_id TEXT NOT NULL, role_id TEXT, status TEXT NOT NULL,
 notebook_id TEXT, notebook_marker TEXT, notebook_state TEXT NOT NULL DEFAULT 'none',
 resources_message_id TEXT, resources_state TEXT NOT NULL DEFAULT 'none',
 thread_id TEXT, thread_marker TEXT, thread_state TEXT NOT NULL DEFAULT 'none',
 panel_message_id TEXT, panel_state TEXT NOT NULL DEFAULT 'none',
 updated_at INTEGER NOT NULL, last_error TEXT,
 PRIMARY KEY(guild_id,user_id)
);
CREATE TABLE IF NOT EXISTS staff_onboarding_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, user_id TEXT,
 actor_id TEXT, role_id TEXT, kind TEXT NOT NULL, created_at INTEGER NOT NULL,
 detail TEXT, delivery TEXT NOT NULL DEFAULT 'none', destination_id TEXT, message_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_staff_onboarding_pending ON staff_onboarding_events(delivery,guild_id,id);
CREATE TABLE IF NOT EXISTS staff_onboarding_role_grants (
 guild_id TEXT NOT NULL, user_id TEXT NOT NULL, role_id TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','processed','cancelled')),
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
 PRIMARY KEY(guild_id,user_id,role_id)
);
CREATE INDEX IF NOT EXISTS idx_staff_onboarding_role_grants_queue ON staff_onboarding_role_grants(guild_id,state,user_id);
CREATE TABLE IF NOT EXISTS staff_onboarding_role_triggers (
 guild_id TEXT NOT NULL, user_id TEXT NOT NULL, role_id TEXT NOT NULL,
 state TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
 PRIMARY KEY(guild_id,user_id,role_id)
);
CREATE INDEX IF NOT EXISTS idx_onboarding_trigger_queue ON staff_onboarding_role_triggers(guild_id,user_id,state,created_at);
CREATE TABLE IF NOT EXISTS onboarding_checklist_tasks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, role_id TEXT NOT NULL,
 title TEXT NOT NULL, required INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1,
 created_at INTEGER NOT NULL, created_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS onboarding_tasks_role ON onboarding_checklist_tasks(guild_id,role_id,active,id);
CREATE TABLE IF NOT EXISTS onboarding_checklist_progress (
 task_id INTEGER NOT NULL, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
 completed INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL, actor_id TEXT NOT NULL,
 PRIMARY KEY(task_id,guild_id,user_id)
);
CREATE TABLE IF NOT EXISTS staff_onboarding_resource_parts (
 guild_id TEXT NOT NULL, user_id TEXT NOT NULL, section TEXT NOT NULL, part INTEGER NOT NULL,
 channel_id TEXT NOT NULL, message_id TEXT, state TEXT NOT NULL, content_hash TEXT,
 PRIMARY KEY(guild_id,user_id,section,part)
);
CREATE TABLE IF NOT EXISTS staff_onboarding_completion_role_intents (
 guild_id TEXT NOT NULL, user_id TEXT NOT NULL, onboarding_role_id TEXT NOT NULL,
 completion_role_id TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('pending','applying','applied','failed','uncertain','cancelled','resolved')),
 updated_at INTEGER NOT NULL, error TEXT,
 PRIMARY KEY(guild_id,user_id,onboarding_role_id,completion_role_id)
);
CREATE INDEX IF NOT EXISTS onboarding_completion_role_queue
 ON staff_onboarding_completion_role_intents(guild_id,state,updated_at);
"""
