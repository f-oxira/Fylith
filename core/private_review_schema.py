"""Additive, guild-scoped records for private strike follow-up."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS private_strike_settings (
 guild_id TEXT PRIMARY KEY, channel_id TEXT, reminder_seconds INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS private_strike_notes (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, strike_id INTEGER NOT NULL,
 actor_id TEXT NOT NULL, note TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS private_strike_appeals (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, strike_id INTEGER NOT NULL,
 user_id TEXT NOT NULL, reason TEXT NOT NULL, created_at INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', reviewer_id TEXT, review_note TEXT, reviewed_at INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_private_appeal ON private_strike_appeals(guild_id,strike_id,user_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS private_strike_delivery (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, kind TEXT NOT NULL,
 ref_id INTEGER NOT NULL, strike_id INTEGER NOT NULL, user_id TEXT NOT NULL,
 channel_id TEXT NOT NULL, created_at INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 message_id TEXT, UNIQUE(guild_id,kind,ref_id)
);
CREATE INDEX IF NOT EXISTS private_strike_delivery_state ON private_strike_delivery(guild_id,state,id);
CREATE TABLE IF NOT EXISTS private_strike_outcome_dm (
 appeal_id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', message_id TEXT
);
"""
