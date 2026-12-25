import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.database import Database
from core import applications as apps


class ApplicationCoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'db.sqlite'))
        await self.db.init()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_settings_round_trip_and_validation(self):
        s = await apps.ensure_settings(self.db, 1)
        self.assertEqual(s['enabled'], 0)
        self.assertEqual(s['reviewer_role_ids'], [])
        updated = await apps.set_settings(self.db, 1, enabled=True, cooldown_seconds=3600, reviewer_role_ids=['10', '20'], accepted_role_ids=['30'], trigger_onboarding=True, instructions='  hello  ')
        self.assertEqual(updated['enabled'], 1)
        self.assertEqual(updated['cooldown_seconds'], 3600)
        self.assertEqual(updated['reviewer_role_ids'], ['10', '20'])
        self.assertEqual(updated['accepted_role_ids'], ['30'])
        self.assertEqual(updated['trigger_onboarding'], 1)
        self.assertEqual(updated['instructions'], 'hello')
        with self.assertRaises(ValueError):
            await apps.set_settings(self.db, 1, cooldown_seconds=-1)

    async def test_question_crud_reorder_and_limits(self):
        await apps.ensure_settings(self.db, 1)
        q1, _ = await apps.add_question(self.db, 1, 'Why?', required=True, max_length=200, style='paragraph', actor_id=9)
        q2, _ = await apps.add_question(self.db, 1, 'Age?', required=False, max_length=50, style='short', actor_id=9)
        q3, _ = await apps.add_question(self.db, 1, 'Notes?', required=False, max_length=100, style='paragraph', actor_id=9)
        rows = await apps.list_questions(self.db, 1)
        self.assertEqual([r['id'] for r in rows], [q1, q2, q3])
        ok, _ = await apps.reorder_question(self.db, 1, q3, 1, actor_id=9)
        self.assertTrue(ok)
        rows = await apps.list_questions(self.db, 1)
        self.assertEqual([r['id'] for r in rows], [q3, q1, q2])
        ok, _ = await apps.edit_question(self.db, 1, q1, label='Why apply?', required=False, max_length=300, style='short', actor_id=9)
        self.assertTrue(ok)
        q = await apps.get_question(self.db, 1, q1)
        self.assertEqual(q['label'], 'Why apply?')
        self.assertEqual(q['required'], 0)
        self.assertEqual(q['style'], 'short')
        ok, _ = await apps.remove_question(self.db, 1, q3, actor_id=9)
        self.assertTrue(ok)
        rows = await apps.list_questions(self.db, 1)
        self.assertEqual([r['id'] for r in rows], [q1, q2])
        self.assertEqual([r['position'] for r in rows], [1, 2])

    async def test_question_validation(self):
        await apps.ensure_settings(self.db, 1)
        with self.assertRaises(ValueError):
            await apps.add_question(self.db, 1, '', required=True)
        with self.assertRaises(ValueError):
            await apps.add_question(self.db, 1, 'x' * 100, required=True)
        with self.assertRaises(ValueError):
            await apps.add_question(self.db, 1, 'ok', style='weird')
        with self.assertRaises(ValueError):
            await apps.add_question(self.db, 1, 'ok', max_length=5000)

    async def test_multistep_draft_save_and_submit(self):
        await apps.set_settings(self.db, 1, enabled=True)
        qids = []
        for i in range(7):  # 2 modal steps
            qid, _ = await apps.add_question(self.db, 1, f'Question {i+1}', required=True, max_length=200, style='short', actor_id=1)
            qids.append(qid)
        aid, msg = await apps.create_draft(self.db, 1, 100)
        self.assertIsNotNone(aid)
        # save first step only
        ok = await apps.save_answers(self.db, 1, aid, 100, {str(qids[0]): 'a1', str(qids[1]): 'a2', str(qids[2]): 'a3', str(qids[3]): 'a4', str(qids[4]): 'a5'})
        self.assertTrue(ok)
        # submit should fail because last 2 required questions are unanswered
        ok, reason = await apps.submit(self.db, 1, aid, 100)
        self.assertFalse(ok)
        # complete remaining
        ok = await apps.save_answers(self.db, 1, aid, 100, {str(qids[5]): 'a6', str(qids[6]): 'a7'})
        self.assertTrue(ok)
        ok, _ = await apps.submit(self.db, 1, aid, 100)
        self.assertTrue(ok)
        app = await apps.get_application(self.db, 1, aid)
        self.assertEqual(app['status'], 'pending')
        self.assertEqual(app['answers'][str(qids[6])], 'a7')

    async def test_list_and_stats_and_dm_state(self):
        await apps.set_settings(self.db, 1, enabled=True, accepted_role_ids=['42'])
        qid, _ = await apps.add_question(self.db, 1, 'Why?', required=True, max_length=100, style='paragraph', actor_id=1)
        aid, _ = await apps.create_draft(self.db, 1, 100)
        await apps.save_answers(self.db, 1, aid, 100, {str(qid): 'because'})
        await apps.submit(self.db, 1, aid, 100)
        rows = await apps.list_applications(self.db, 1, status='pending')
        self.assertEqual(len(rows), 1)
        counts = await apps.stats(self.db, 1)
        self.assertEqual(counts['pending'], 1)
        await apps.set_dm_state(self.db, 1, aid, 'applicant_dm_state', 'sent')
        app = await apps.get_application(self.db, 1, aid)
        self.assertEqual(app['applicant_dm_state'], 'sent')

    async def test_role_intents_created_and_reconciled_state(self):
        await apps.set_settings(self.db, 1, enabled=True, accepted_role_ids=['42', '43'])
        qid, _ = await apps.add_question(self.db, 1, 'Why?', required=True, max_length=100, style='paragraph', actor_id=1)
        aid, _ = await apps.create_draft(self.db, 1, 100)
        await apps.save_answers(self.db, 1, aid, 100, {str(qid): 'because'})
        await apps.submit(self.db, 1, aid, 100)
        ok = await apps.decide(self.db, 1, aid, 9, 'accepted', 'good')
        self.assertTrue(ok)
        intents = await apps.pending_role_intents(self.db, 1)
        self.assertEqual(len(intents), 2)
        await apps.mark_role_intent(self.db, 1, aid, '42', 'applied', None)
        await apps.mark_role_intent(self.db, 1, aid, '43', 'failed', 'hierarchy')
        intents = await apps.pending_role_intents(self.db, 1)
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0]['role_id'], '43')
        await apps.set_role_apply_state(self.db, 1, aid, 'partial', '1 role failed')
        app = await apps.get_application(self.db, 1, aid)
        self.assertEqual(app['role_apply_state'], 'partial')

    async def test_decision_requires_pending_and_reason(self):
        await apps.set_settings(self.db, 1, enabled=True, accepted_role_ids=['42'])
        qid, _ = await apps.add_question(self.db, 1, 'Why?', required=True, max_length=100, style='paragraph', actor_id=1)
        aid, _ = await apps.create_draft(self.db, 1, 100)
        await apps.save_answers(self.db, 1, aid, 100, {str(qid): 'because'})
        await apps.submit(self.db, 1, aid, 100)
        with self.assertRaises(ValueError):
            await apps.decide(self.db, 1, aid, 9, 'accepted', '')
        ok = await apps.decide(self.db, 1, aid, 9, 'denied', 'no')
        self.assertTrue(ok)
        ok = await apps.decide(self.db, 1, aid, 9, 'accepted', 'late')
        self.assertFalse(ok)


if __name__ == '__main__':
    unittest.main()
