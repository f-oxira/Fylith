SCHEMA = """
CREATE TABLE IF NOT EXISTS aio_channel_intents (
 guild_id TEXT NOT NULL, config_key TEXT NOT NULL, channel_name TEXT NOT NULL,
 channel_type TEXT NOT NULL, state TEXT NOT NULL, channel_id TEXT,
 PRIMARY KEY(guild_id,config_key)
);
"""
