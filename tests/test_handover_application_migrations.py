import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.database import Database


class ApplicationMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_additive_application_migrations_preserve_existing_rows(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = Path(tmp.name) / 'db.sqlite'
            conn = sqlite3.connect(path)
            conn.executescript("""
            CREATE TABLE staff_app_settings (
             guild_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
             cooldown_seconds INTEGER NOT NULL DEFAULT 0, reviewer_role_ids TEXT NOT NULL DEFAULT '[]',
             accepted_role_ids TEXT NOT NULL DEFAULT '[]', trigger_onboarding INTEGER NOT NULL DEFAULT 0,
             panel_channel_id TEXT, review_channel_id TEXT, accepted_channel_id TEXT, denied_channel_id TEXT,
             instructions TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE staff_app_questions (
             id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, position INTEGER NOT NULL,
             label TEXT NOT NULL, required INTEGER NOT NULL DEFAULT 1, max_length INTEGER NOT NULL DEFAULT 1000,
             style TEXT NOT NULL DEFAULT 'paragraph', active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE staff_applications (
             id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
             status TEXT NOT NULL DEFAULT 'draft', questions TEXT NOT NULL, answers TEXT NOT NULL DEFAULT '{}',
             created_at INTEGER NOT NULL, submitted_at INTEGER, updated_at INTEGER NOT NULL,
             reviewer_id TEXT, decision_reason TEXT, decided_at INTEGER, information_request TEXT
            );
            CREATE TABLE staff_app_role_intents (
             guild_id TEXT NOT NULL, application_id INTEGER NOT NULL, user_id TEXT NOT NULL, role_id TEXT NOT NULL,
             state TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(guild_id,application_id,role_id)
            );
            INSERT INTO staff_app_settings(guild_id,enabled,cooldown_seconds,reviewer_role_ids,accepted_role_ids,instructions) VALUES('1',1,60,'[\"9\"]','[\"8\"]','hi');
            INSERT INTO staff_app_questions(guild_id,position,label,required,max_length,style,active) VALUES('1',1,'Why?',1,100,'paragraph',1);
            INSERT INTO staff_applications(guild_id,user_id,status,questions,answers,created_at,updated_at) VALUES('1','10','pending','[]','{}',1,1);
            INSERT INTO staff_app_role_intents(guild_id,application_id,user_id,role_id,state) VALUES('1',1,'10','8','pending');
            """)
            conn.commit()
            conn.close()

            db = Database(str(path))
            await db.init()
            # old data preserved
            row = await db.fetchone('SELECT * FROM staff_app_settings WHERE guild_id=?', ('1',))
            self.assertEqual(row['enabled'], 1)
            self.assertEqual(row['instructions'], 'hi')
            # new columns exist
            self.assertIn('panel_message_id', row.keys())
            self.assertEqual(row['departure_policy'],'retain')
            app = await db.fetchone('SELECT * FROM staff_applications WHERE id=1')
            self.assertEqual(app['status'], 'pending')
            self.assertIn('review_message_id', app.keys())
            self.assertEqual(app['applicant_dm_state'], 'none')
            intent = await db.fetchone('SELECT * FROM staff_app_role_intents WHERE application_id=1')
            self.assertIn('error', intent.keys())
            await db.execute("INSERT INTO staff_app_onboarding_intents(guild_id,application_id,user_id,state,created_at,updated_at) VALUES('1',1,'10','processing',1,1)")
            await db.init()
            recovered=await db.fetchone("SELECT state,last_error FROM staff_app_onboarding_intents WHERE guild_id='1' AND application_id=1")
            self.assertEqual(recovered['state'],'pending')
            self.assertIn('Recovered',recovered['last_error'])
            await db.close()
        finally:
            tmp.cleanup()
