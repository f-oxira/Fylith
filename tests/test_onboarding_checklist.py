import tempfile
import unittest
from pathlib import Path
from core.database import Database,now_epoch
from core.onboarding_checklist import add_task,remove_task,set_progress,progress


class ChecklistTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'db'
        self.db=Database(str(self.path));await self.db.init()
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','4','9')")
        await self.db.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,updated_at) VALUES('1','10','4','accepted',?)",(now_epoch(),))
    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()
    async def test_required_optional_progress_and_restart(self):
        a=await add_task(self.db,1,4,'Read rules',True,20)
        b=await add_task(self.db,1,4,'Optional introduction',False,20)
        self.assertTrue(await set_progress(self.db,1,10,a,True,10))
        await self.db.close();self.db=Database(str(self.path));await self.db.init()
        member,rows=await progress(self.db,1,10)
        self.assertEqual([(r['id'],r['required'],r['completed']) for r in rows],[(a,1,1),(b,0,0)])
        self.assertEqual(member['status'],'accepted')
    async def test_isolation_and_unauthorised_actor(self):
        task=await add_task(self.db,1,4,'Read rules',True,20)
        self.assertIsNone(await add_task(self.db,2,4,'Wrong guild',True,20))
        self.assertFalse(await set_progress(self.db,2,10,task,True,10))
        with self.assertRaises(ValueError):await set_progress(self.db,1,10,task,True,99)
        self.assertEqual(await self.db.fetchall('SELECT * FROM onboarding_checklist_progress'),[])
    async def test_override_is_audited_and_task_retirement_preserves_history(self):
        task=await add_task(self.db,1,4,'Training',True,20)
        with self.assertRaises(ValueError):await set_progress(self.db,1,10,task,True,20,manager_override=True,reason='')
        self.assertTrue(await set_progress(self.db,1,10,task,True,20,manager_override=True,reason='Verified in person'))
        event=await self.db.fetchone("SELECT * FROM staff_onboarding_events WHERE kind='checklist_override'")
        self.assertEqual((event['actor_id'],event['user_id']),('20','10'))
        self.assertIn('Verified in person',event['detail'])
        self.assertTrue(await remove_task(self.db,1,task,20))
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM onboarding_checklist_progress')),1)
        self.assertFalse(await set_progress(self.db,1,10,task,True,10))
        self.assertEqual((await progress(self.db,1,10))[1],[])
    async def test_role_or_inactive_session_cannot_update(self):
        task=await add_task(self.db,1,4,'Read',True,20)
        await self.db.execute("UPDATE staff_onboarding_members SET role_id='5' WHERE guild_id='1' AND user_id='10'")
        self.assertFalse(await set_progress(self.db,1,10,task,True,10))
        await self.db.execute("UPDATE staff_onboarding_members SET role_id='4',status='declined' WHERE guild_id='1' AND user_id='10'")
        self.assertFalse(await set_progress(self.db,1,10,task,True,10))

class ChecklistCommandAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_manager_cannot_add_or_override(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock,patch
        from cogs.staff_onboarding_commands import StaffOnboardingGroup
        bot=SimpleNamespace(db=object());group=StaffOnboardingGroup(bot)
        i=SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.staff_onboarding_commands.is_manager',AsyncMock(return_value=False)):
            await group.get_command('task-add').callback(group,i,None,'bad',True)
            await group.get_command('task-override').callback(group,i,None,1,True,'bad')
        self.assertEqual(i.response.send_message.await_count,2)
        self.assertTrue(all('Manager+' in c.args[0] for c in i.response.send_message.await_args_list))
