"""Additive storage for the private staff-applications workflow."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS staff_app_settings (
 guild_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
 cooldown_seconds INTEGER NOT NULL DEFAULT 0, reviewer_role_ids TEXT NOT NULL DEFAULT '[]',
 accepted_role_ids TEXT NOT NULL DEFAULT '[]', trigger_onboarding INTEGER NOT NULL DEFAULT 0,
 panel_channel_id TEXT, review_channel_id TEXT, accepted_channel_id TEXT, denied_channel_id TEXT,
 instructions TEXT NOT NULL DEFAULT '', panel_message_id TEXT, departure_policy TEXT NOT NULL DEFAULT 'retain'
);
CREATE TABLE IF NOT EXISTS staff_app_questions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, position INTEGER NOT NULL,
 label TEXT NOT NULL, required INTEGER NOT NULL DEFAULT 1, max_length INTEGER NOT NULL DEFAULT 1000,
 style TEXT NOT NULL DEFAULT 'paragraph', active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS staff_app_questions_guild ON staff_app_questions(guild_id,active,position,id);
CREATE TABLE IF NOT EXISTS staff_applications (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'draft', questions TEXT NOT NULL, answers TEXT NOT NULL DEFAULT '{}',
 created_at INTEGER NOT NULL, submitted_at INTEGER, updated_at INTEGER NOT NULL,
 reviewer_id TEXT, decision_reason TEXT, decided_at INTEGER, information_request TEXT,
 review_message_id TEXT, review_channel_id TEXT, archive_message_id TEXT, archive_channel_id TEXT,
 applicant_dm_state TEXT NOT NULL DEFAULT 'none', decision_dm_state TEXT NOT NULL DEFAULT 'none',
 role_apply_state TEXT NOT NULL DEFAULT 'none', role_apply_error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS staff_app_single_open ON staff_applications(guild_id,user_id)
 WHERE status IN ('draft','pending','information_requested');
CREATE TABLE IF NOT EXISTS staff_app_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, application_id INTEGER NOT NULL,
 actor_id TEXT NOT NULL, kind TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_app_role_intents (
 guild_id TEXT NOT NULL, application_id INTEGER NOT NULL, user_id TEXT NOT NULL, role_id TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', updated_at INTEGER, error TEXT,
 PRIMARY KEY(guild_id,application_id,role_id)
);
CREATE INDEX IF NOT EXISTS staff_app_role_intents_state ON staff_app_role_intents(guild_id,state,application_id);
CREATE INDEX IF NOT EXISTS staff_applications_status ON staff_applications(guild_id,status,id);
CREATE TABLE IF NOT EXISTS staff_app_message_intents (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, kind TEXT NOT NULL,
 subject_id TEXT NOT NULL, destination_id TEXT NOT NULL, marker TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL CHECK(state IN ('sending','uncertain','sent','missing')),
 message_id TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
 actor_id TEXT NOT NULL, resolved_by TEXT, resolution TEXT
);
DROP INDEX IF EXISTS staff_app_message_active;
CREATE UNIQUE INDEX IF NOT EXISTS staff_app_panel_message_active ON staff_app_message_intents(guild_id,kind,subject_id)
 WHERE kind='panel' AND state IN ('sending','uncertain');
CREATE UNIQUE INDEX IF NOT EXISTS staff_app_review_message_active ON staff_app_message_intents(guild_id,kind,subject_id)
 WHERE kind IN ('review','archive') AND state != 'missing';
CREATE TABLE IF NOT EXISTS staff_app_dm_outbox (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, application_id INTEGER NOT NULL,
 user_id TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','failed','uncertain','resolved')),
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, resolved_by TEXT, resolution TEXT
);
CREATE INDEX IF NOT EXISTS staff_app_dm_outbox_pending ON staff_app_dm_outbox(state,id);
CREATE TABLE IF NOT EXISTS staff_app_dm_sessions (
 guild_id TEXT NOT NULL, application_id INTEGER NOT NULL, user_id TEXT NOT NULL,
 question_index INTEGER NOT NULL DEFAULT 0, prompt_message_id TEXT,
 last_answer_message_id TEXT, state TEXT NOT NULL DEFAULT 'paused'
 CHECK(state IN ('active','processing','paused','complete','cancelled')),
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
 PRIMARY KEY(guild_id,application_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS staff_app_dm_sessions_one_active_user
 ON staff_app_dm_sessions(user_id) WHERE state IN ('active','processing');
CREATE INDEX IF NOT EXISTS staff_app_dm_sessions_state ON staff_app_dm_sessions(state,user_id);
CREATE TABLE IF NOT EXISTS staff_app_onboarding_intents (
 guild_id TEXT NOT NULL, application_id INTEGER NOT NULL, user_id TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','processing','done','skipped')),
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, last_error TEXT,
 PRIMARY KEY(guild_id,application_id)
);
CREATE INDEX IF NOT EXISTS staff_app_onboarding_pending ON staff_app_onboarding_intents(state,updated_at,guild_id);
"""
