"""Durable intent and ownership information for one bot-managed AutoMod rule."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS ping_protection_rules (
 guild_id TEXT PRIMARY KEY, marker TEXT NOT NULL, rule_id TEXT,
 desired_users TEXT NOT NULL DEFAULT '[]', applied_keywords TEXT NOT NULL DEFAULT '[]',
 applied_enabled INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'ready',
 updated_at INTEGER NOT NULL
);
"""
