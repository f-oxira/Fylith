"""Explicit opt-in-by-creation registry; existing channels are never enrolled."""
SCHEMA="""
CREATE TABLE IF NOT EXISTS ticket_category_refresh_settings (
 guild_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL,
 updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_category_refresh_setting_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 enabled INTEGER NOT NULL, occurred_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_category_refresh (
 ticket_id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, channel_id TEXT NOT NULL,
 category_id TEXT NOT NULL, baseline TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready',
 pending_baseline TEXT, pending_before TEXT, pending_after TEXT, pending_claim_snapshot TEXT,
 pending_staff_id TEXT, pending_claim_before TEXT,
 updated_at INTEGER NOT NULL, last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_ticket_category_refresh_guild ON ticket_category_refresh(guild_id,state);
CREATE TABLE IF NOT EXISTS ticket_category_refresh_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, guild_id TEXT NOT NULL,
 actor_id TEXT NOT NULL, action TEXT NOT NULL, occurred_at INTEGER NOT NULL,
 old_state TEXT NOT NULL, old_error TEXT, old_baseline TEXT,
 pending_baseline TEXT, pending_before TEXT, pending_after TEXT,
 pending_staff_id TEXT, pending_claim_before TEXT, pending_claim_after TEXT,
 observed_category TEXT NOT NULL, observed_channel TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ticket_category_refresh_audit_ticket ON ticket_category_refresh_audit(guild_id,ticket_id,id);
"""
