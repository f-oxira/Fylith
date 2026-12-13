"""Additive tables for events and staff disciplinary records."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS managed_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, title TEXT NOT NULL,
 description TEXT NOT NULL, prize TEXT NOT NULL, starts_at INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'upcoming', revision INTEGER NOT NULL DEFAULT 0, creator_id TEXT NOT NULL,
 created_at INTEGER NOT NULL, ended_at INTEGER, winner_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_managed_events_guild_status ON managed_events(guild_id,status,starts_at);
CREATE TABLE IF NOT EXISTS managed_event_entries (
 event_id INTEGER NOT NULL, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
 joined_at INTEGER NOT NULL, PRIMARY KEY(event_id,user_id)
);
CREATE TABLE IF NOT EXISTS managed_event_posts (
 id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL, guild_id TEXT NOT NULL,
 channel_id TEXT NOT NULL, message_id TEXT UNIQUE, marker TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'posting', dirty INTEGER NOT NULL DEFAULT 1, next_attempt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_managed_event_posts_event ON managed_event_posts(event_id,state,dirty);
CREATE TABLE IF NOT EXISTS strike_settings (
 guild_id TEXT PRIMARY KEY, maximum INTEGER NOT NULL DEFAULT 3,
 default_duration INTEGER DEFAULT 2592000, dm_enabled INTEGER NOT NULL DEFAULT 1,
 announce_channel_id TEXT, log_channel_id TEXT, auto_expiry INTEGER NOT NULL DEFAULT 1,
 manager_roles TEXT NOT NULL DEFAULT '[]', remove_roles TEXT NOT NULL DEFAULT '[]', maximum_alert_role_id TEXT
);
CREATE TABLE IF NOT EXISTS strike_alert_role_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 old_role_id TEXT, new_role_id TEXT, changed_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_strikes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
 issuer_id TEXT NOT NULL, amount INTEGER NOT NULL, remaining INTEGER NOT NULL, reason TEXT NOT NULL,
 issued_at INTEGER NOT NULL, expires_at INTEGER, state TEXT NOT NULL DEFAULT 'active',
 removed_by TEXT, removed_at INTEGER, remove_reason TEXT
);
CREATE TABLE IF NOT EXISTS staff_strike_removals (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, strike_id INTEGER NOT NULL,
 actor_id TEXT NOT NULL, amount INTEGER NOT NULL, reason TEXT NOT NULL, removed_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_staff_strikes_user ON staff_strikes(guild_id,user_id,state,expires_at);
CREATE TABLE IF NOT EXISTS staff_strike_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, strike_id INTEGER NOT NULL,
 kind TEXT NOT NULL, user_id TEXT NOT NULL, actor_id TEXT, amount INTEGER NOT NULL,
 reason TEXT NOT NULL, occurred_at INTEGER NOT NULL, total INTEGER NOT NULL,
 maximum INTEGER NOT NULL, expires_at INTEGER, log_channel_id TEXT, removal_reason TEXT,
 delivery_state TEXT NOT NULL DEFAULT 'pending', message_id TEXT, next_attempt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_staff_strike_events_delivery ON staff_strike_events(delivery_state,next_attempt,id);
"""
