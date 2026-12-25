"""Durable audit for staff moderation and member warnings."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS moderation_cases (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 target_id TEXT, action TEXT NOT NULL, reason TEXT NOT NULL, duration_seconds INTEGER,
 channel_id TEXT, state TEXT NOT NULL, created_at INTEGER NOT NULL, last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_moderation_cases_member ON moderation_cases(guild_id,target_id,id);
CREATE TABLE IF NOT EXISTS moderation_permissions (
 guild_id TEXT NOT NULL, action TEXT NOT NULL, role_id TEXT NOT NULL,
 PRIMARY KEY(guild_id,action,role_id)
);
CREATE TABLE IF NOT EXISTS moderation_settings (
 guild_id TEXT PRIMARY KEY, log_channel_id TEXT
);
CREATE TABLE IF NOT EXISTS moderation_log_deliveries (
 case_id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, log_channel_id TEXT NOT NULL,
 log_state TEXT NOT NULL DEFAULT 'pending', log_message_id TEXT,
 thread_state TEXT NOT NULL DEFAULT 'pending', thread_id TEXT, last_error TEXT
);
CREATE TABLE IF NOT EXISTS moderation_config_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 action TEXT NOT NULL, target TEXT, created_at INTEGER NOT NULL
);
"""
