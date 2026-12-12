import tempfile
import unittest
from pathlib import Path
from core.database import Database, now_epoch
from core.onboarding_checklist import add_task, set_progress
from core.onboarding_completion import mark_complete, pending_intents, resolve_intent, set_completion_roles


class OnboardingCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'db.sqlite'
        self.db=Database(str(self.path));await self.db.init()
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','4','9')")
        await self.db.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,notebook_id,notebook_state,resources_state,updated_at) VALUES('1','10','4','accepted','50','ready','sent',?)",(now_epoch(),))
    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()

    async def test_required_tasks_gate_completion_and_create_role_intents_once(self):
        task=await add_task(self.db,1,4,'Read and acknowledge policy',True,20)
        await set_completion_roles(self.db,1,4,[70,71,70])
        self.assertFalse(await mark_complete(self.db,1,10))
        self.assertEqual((await self.db.fetchone("SELECT status FROM staff_onboarding_members WHERE user_id='10'"))['status'],'accepted')
        self.assertTrue(await set_progress(self.db,1,10,task,True,10))
        self.assertTrue(await mark_complete(self.db,1,10))
        self.assertEqual((await self.db.fetchone("SELECT status FROM staff_onboarding_members WHERE user_id='10'"))['status'],'completed')
        rows=await pending_intents(self.db,1)
        self.assertEqual([r['completion_role_id'] for r in rows],['70','71'])
        self.assertTrue(await mark_complete(self.db,1,10))
        self.assertEqual(len(await pending_intents(self.db,1)),2)
        self.assertEqual((await self.db.fetchone("SELECT COUNT(*) n FROM staff_onboarding_events WHERE kind='onboarding_completed'"))['n'],1)

    async def test_no_required_tasks_keeps_legacy_completion_and_empty_rewards(self):
        self.assertTrue(await mark_complete(self.db,1,10))
        self.assertEqual((await self.db.fetchone("SELECT status FROM staff_onboarding_members WHERE user_id='10'"))['status'],'completed')
        self.assertEqual(await pending_intents(self.db,1),[])

    async def test_configured_rewards_are_scheduled_for_already_completed_members(self):
        self.assertTrue(await mark_complete(self.db,1,10))
        self.assertTrue(await set_completion_roles(self.db,1,4,[72]))
        rows=await pending_intents(self.db,1)
        self.assertEqual([row['completion_role_id'] for row in rows],['72'])

    async def test_resolution_requires_exact_guild_state_and_failed_retry_is_explicit(self):
        await set_completion_roles(self.db,1,4,[70])
        self.assertTrue(await mark_complete(self.db,1,10))
        self.assertTrue(await self.db.execute_changed("UPDATE staff_onboarding_completion_role_intents SET state='failed',error='forbidden' WHERE guild_id='1'"))
        self.assertFalse(await resolve_intent(self.db,2,10,4,70,99,'retry_failed'))
        self.assertFalse(await resolve_intent(self.db,1,10,4,70,99,'mark_applied'))
        self.assertTrue(await resolve_intent(self.db,1,10,4,70,99,'retry_failed'))
        self.assertEqual((await self.db.fetchone("SELECT state FROM staff_onboarding_completion_role_intents WHERE guild_id='1'"))['state'],'pending')
        self.assertFalse(await resolve_intent(self.db,1,10,4,70,99,'retry_failed'))

    async def test_legacy_onboarding_role_table_gets_additive_column(self):
        await self.db.close()
        import sqlite3
        old_path=Path(self.tmp.name)/'legacy.sqlite'
        conn=sqlite3.connect(old_path)
        conn.execute('''CREATE TABLE staff_onboarding_roles (
            guild_id TEXT NOT NULL, role_id TEXT NOT NULL, emoji TEXT NOT NULL DEFAULT '',
            notebook_category_id TEXT NOT NULL, notebook_template TEXT NOT NULL DEFAULT '{emoji}-{username}-notebook',
            senior_role_id TEXT, welcome TEXT NOT NULL DEFAULT '', guide TEXT NOT NULL DEFAULT '',
            rules TEXT NOT NULL DEFAULT '', training TEXT NOT NULL DEFAULT '', responsibilities TEXT NOT NULL DEFAULT '',
            support TEXT NOT NULL DEFAULT '', PRIMARY KEY(guild_id,role_id))''')
        conn.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','4','9')")
        conn.commit();conn.close()
        legacy=Database(str(old_path));await legacy.init()
        try:
            cols={r['name'] for r in await legacy.fetchall('PRAGMA table_info(staff_onboarding_roles)')}
            self.assertIn('completion_role_ids',cols)
            self.assertEqual((await legacy.fetchone("SELECT completion_role_ids FROM staff_onboarding_roles WHERE guild_id='1' AND role_id='4'"))['completion_role_ids'],'[]')
        finally:
            await legacy.close()
        self.db=Database(str(self.path));await self.db.init()
