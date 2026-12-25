"""Additive ticket escalation and winner reminder records."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS test_ticket_settings (
 guild_id TEXT PRIMARY KEY, panel_channel_id TEXT NOT NULL, category_id TEXT NOT NULL,
 panel_message_id TEXT
);
CREATE TABLE IF NOT EXISTS test_ticket_jobs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
 kind TEXT NOT NULL, category_id TEXT NOT NULL, marker TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL, channel_id TEXT, created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_unresolved_test_ticket ON test_ticket_jobs(guild_id,user_id) WHERE state IN ('creating','uncertain');
CREATE TABLE IF NOT EXISTS test_ticket_metadata (
 ticket_id INTEGER PRIMARY KEY, channel_id TEXT NOT NULL UNIQUE, host_id TEXT
);
CREATE TABLE IF NOT EXISTS ticket_assistance_settings (
 guild_id TEXT PRIMARY KEY, escalation_channel_id TEXT,
 winner_reminder_seconds INTEGER NOT NULL DEFAULT 0, winner_enabled_at INTEGER
);
CREATE TABLE IF NOT EXISTS ticket_escalations (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL,
 requester_id TEXT NOT NULL, reason TEXT NOT NULL, created_at INTEGER NOT NULL,
 channel_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', message_id TEXT
);
CREATE TABLE IF NOT EXISTS winner_claim_notices (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL UNIQUE,
 winner_id TEXT NOT NULL, due_at INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending', message_id TEXT
);
"""
