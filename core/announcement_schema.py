"""Opt-in announcement mention policy; defaults never notify anyone."""
SCHEMA = """
CREATE TABLE IF NOT EXISTS announcement_mentions (
 guild_id TEXT PRIMARY KEY,
 enabled INTEGER NOT NULL DEFAULT 0,
 broadcast TEXT NOT NULL DEFAULT 'none',
 roles TEXT NOT NULL DEFAULT '[]',
 users TEXT NOT NULL DEFAULT '[]'
);
"""
