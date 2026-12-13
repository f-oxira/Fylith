import asyncio
import tempfile
import unittest
from pathlib import Path
from core.database import Database
from core import applications as apps


class ApplicationStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        await self.db.execute("INSERT INTO staff_app_settings(guild_id,enabled,accepted_role_ids) VALUES('1',1,'[\"42\"]')")
        self.q=await self.db.execute("INSERT INTO staff_app_questions(guild_id,position,label,required,max_length,style) VALUES('1',1,'Why apply?',1,100,'paragraph')")
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def submitted(self):
        aid,_=await apps.create_draft(self.db,1,10)
        await apps.save_answers(self.db,1,aid,10,{str(self.q):'I can help.'})
        self.assertTrue((await apps.submit(self.db,1,aid,10))[0]);return aid
    async def test_required_validation_and_private_owner(self):
        aid,_=await apps.create_draft(self.db,1,10)
        self.assertFalse((await apps.submit(self.db,1,aid,10))[0])
        self.assertFalse(await apps.save_answers(self.db,1,aid,11,{str(self.q):'wrong user'}))
        self.assertFalse(await apps.save_answers(self.db,2,aid,10,{str(self.q):'wrong guild'}))
        with self.assertRaises(ValueError):await apps.save_answers(self.db,1,aid,10,{str(self.q):'a'*101})
        self.assertTrue(await apps.save_answers(self.db,1,aid,10,{str(self.q):'Answer'}))
        self.assertTrue((await apps.submit(self.db,1,aid,10))[0])
    async def test_closed_and_one_open_application(self):
        aid,_=await apps.create_draft(self.db,1,10)
        duplicate,_=await apps.create_draft(self.db,1,10);self.assertIsNone(duplicate)
        await self.db.execute("UPDATE staff_app_settings SET enabled=0 WHERE guild_id='1'")
        self.assertFalse((await apps.submit(self.db,1,aid,10))[0])
        self.assertIsNone((await apps.create_draft(self.db,1,11))[0])
    async def test_request_information_preserves_original_answers(self):
        aid=await self.submitted()
        self.assertTrue(await apps.request_information(self.db,1,aid,20,'Can you clarify?'))
        self.assertFalse(await apps.answer_information(self.db,1,aid,11,'Not mine'))
        self.assertTrue(await apps.answer_information(self.db,1,aid,10,'Yes'))
        row=await self.db.fetchone('SELECT * FROM staff_applications WHERE id=?',(aid,))
        self.assertEqual(row['status'],'pending');self.assertIn('I can help.',row['answers']);self.assertIn('Can you clarify?',row['answers'])
    async def test_concurrent_decisions_commit_once_and_only_accept_has_intent(self):
        aid=await self.submitted()
        results=await asyncio.gather(apps.decide(self.db,1,aid,20,'accepted','Yes'),apps.decide(self.db,1,aid,21,'denied','No'))
        self.assertEqual(sum(results),1)
        row=await self.db.fetchone('SELECT status FROM staff_applications WHERE id=?',(aid,))
        intents=await self.db.fetchall('SELECT * FROM staff_app_role_intents WHERE application_id=?',(aid,))
        self.assertEqual(len(intents),1 if row['status']=='accepted' else 0)
        if intents:self.assertEqual(intents[0]['state'],'pending')
    async def test_departure_policy_retains_by_default_or_closes_without_deleting_content(self):
        aid=await self.submitted()
        self.assertEqual(await apps.close_open_applications_for_departed_member(self.db,1,10),0)
        row=await apps.get_application(self.db,1,aid)
        self.assertEqual(row['status'],'pending')
        await apps.set_settings(self.db,1,departure_policy='close_open')
        self.assertEqual(await apps.close_open_applications_for_departed_member(self.db,1,10),1)
        row=await apps.get_application(self.db,1,aid)
        self.assertEqual(row['status'],'departed')
        self.assertIn('I can help.',row['answers'].values())
        dm=await self.db.fetchone('SELECT state,resolution FROM staff_app_dm_outbox WHERE application_id=?',(aid,))
        self.assertEqual((dm['state'],dm['resolution']),('resolved','member_departed'))
        event=await self.db.fetchone("SELECT kind FROM staff_app_events WHERE application_id=? ORDER BY id DESC LIMIT 1",(aid,))
        self.assertEqual(event['kind'],'member_departed')

    async def test_invalid_departure_policy_is_rejected(self):
        with self.assertRaises(ValueError):await apps.set_settings(self.db,1,departure_policy='delete')

    async def test_cooldown_and_snapshot(self):
        await self.db.execute("UPDATE staff_app_settings SET cooldown_seconds=99999 WHERE guild_id='1'")
        aid=await self.submitted()
        await self.db.execute("UPDATE staff_app_questions SET label='Changed later' WHERE id=?",(self.q,))
        row=await self.db.fetchone('SELECT questions FROM staff_applications WHERE id=?',(aid,))
        self.assertIn('Why apply?',row['questions'])
        self.assertTrue(await apps.decide(self.db,1,aid,20,'denied','No'))
        new,reason=await apps.create_draft(self.db,1,10)
        self.assertIsNone(new);self.assertIn('cooldown',reason)
