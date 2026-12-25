"""Auditable winner deadlines and conservative Active Ticket role ownership."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS winner_ticket_deadlines (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL, channel_id TEXT NOT NULL,
 winner_id TEXT NOT NULL, started_by TEXT NOT NULL, requested_at INTEGER NOT NULL,
 due_at INTEGER NOT NULL, state TEXT NOT NULL, notice_message_id TEXT, closed_at INTEGER,
 last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_winner_deadline_due ON winner_ticket_deadlines(state,due_at);
CREATE TABLE IF NOT EXISTS winner_deadline_archive_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, deadline_id INTEGER NOT NULL, guild_id TEXT NOT NULL,
 ticket_id INTEGER NOT NULL, channel_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 control_message_id TEXT NOT NULL, observed_overwrites TEXT NOT NULL, reviewed_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_winner_archive_audit_deadline ON winner_deadline_archive_audit(guild_id,deadline_id,id);
CREATE TABLE IF NOT EXISTS winner_deadline_archive_jobs (
 deadline_id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL, channel_id TEXT NOT NULL,
 category_id TEXT, ticket_closed_at TEXT NOT NULL, before_name TEXT NOT NULL, before_topic TEXT, before_overwrites TEXT NOT NULL,
 after_name TEXT NOT NULL, after_topic TEXT, after_overwrites TEXT NOT NULL, host_id TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', last_error TEXT, control_message_id TEXT, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_winner_archive_pending ON winner_deadline_archive_jobs(state,deadline_id);
CREATE TABLE IF NOT EXISTS winner_deadline_archive_actions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, deadline_id INTEGER NOT NULL, guild_id TEXT NOT NULL,
 actor_id TEXT NOT NULL, action TEXT NOT NULL, occurred_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_winner_deadline ON winner_ticket_deadlines(guild_id,ticket_id)
 WHERE state IN ('notifying','uncertain','active','expired') AND closed_at IS NULL;
CREATE TABLE IF NOT EXISTS active_winner_role_settings (
 guild_id TEXT PRIMARY KEY, role_id TEXT, enabled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS active_winner_role_grants (
 guild_id TEXT NOT NULL, user_id TEXT NOT NULL, role_id TEXT NOT NULL,
 state TEXT NOT NULL, updated_at INTEGER NOT NULL, last_error TEXT,
 PRIMARY KEY(guild_id,user_id,role_id)
);
CREATE INDEX IF NOT EXISTS idx_active_winner_role_grants_state ON active_winner_role_grants(guild_id,state);
CREATE TABLE IF NOT EXISTS active_winner_role_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, role_id TEXT,
 user_id TEXT, actor_id TEXT, action TEXT NOT NULL, at INTEGER NOT NULL, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_active_winner_role_audit ON active_winner_role_audit(guild_id,id);
CREATE TRIGGER IF NOT EXISTS active_winner_role_audit_insert AFTER INSERT ON active_winner_role_grants BEGIN
 INSERT INTO active_winner_role_audit(guild_id,role_id,user_id,action,at,detail)
 VALUES(NEW.guild_id,NEW.role_id,NEW.user_id,'state:'||NEW.state,NEW.updated_at,NEW.last_error);
END;
CREATE TRIGGER IF NOT EXISTS active_winner_role_audit_update AFTER UPDATE OF state ON active_winner_role_grants
WHEN OLD.state<>NEW.state BEGIN
 INSERT INTO active_winner_role_audit(guild_id,role_id,user_id,action,at,detail)
 VALUES(NEW.guild_id,NEW.role_id,NEW.user_id,'state:'||NEW.state,NEW.updated_at,NEW.last_error);
END;
"""
