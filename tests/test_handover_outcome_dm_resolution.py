import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.database import Database, now_epoch
from cogs.private_strikes import PrivateStrikeService


class OutcomeDMResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'db.sqlite'))
        await self.db.init()
        self.bot = SimpleNamespace(db=self.db, fetch_user=AsyncMock())
        self.service = PrivateStrikeService(self.bot)
        await self.db.execute("INSERT INTO strike_settings(guild_id,maximum) VALUES('1',3)")
        self.strike = await self.db.execute("INSERT INTO staff_strikes(guild_id,user_id,issuer_id,amount,remaining,reason,issued_at,state) VALUES('1','10','20',2,2,'reason',?,'active')", (now_epoch(),))
        self.appeal = await self.db.execute("INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at,status,reviewer_id,review_note,reviewed_at) VALUES('1',?,'10','please review',?,'denied','20','No',?)", (self.strike, now_epoch(), now_epoch()))
        await self.db.execute("INSERT INTO private_strike_outcome_dm(appeal_id,guild_id,user_id,state) VALUES(?,?,?,?)", (self.appeal, '1', '10', 'uncertain'))

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_uncertain_cannot_be_resent_but_can_be_marked_resolved(self):
        msg = await self.service.resolve_outcome_dm('1', self.appeal, 'retry_failed')
        self.assertIn('must not be resent', msg.lower())
        row = await self.db.fetchone('SELECT state FROM private_strike_outcome_dm WHERE appeal_id=?', (self.appeal,))
        self.assertEqual(row['state'], 'uncertain')
        msg = await self.service.resolve_outcome_dm('1', self.appeal, 'mark_resolved')
        self.assertIn('resolved', msg.lower())
        row = await self.db.fetchone('SELECT state FROM private_strike_outcome_dm WHERE appeal_id=?', (self.appeal,))
        self.assertEqual(row['state'], 'resolved')

    async def test_failed_can_be_requeued_or_resolved(self):
        await self.db.execute("UPDATE private_strike_outcome_dm SET state='failed' WHERE appeal_id=?", (self.appeal,))
        msg = await self.service.resolve_outcome_dm('1', self.appeal, 'retry_failed')
        self.assertIn('re-queued', msg.lower())
        row = await self.db.fetchone('SELECT state FROM private_strike_outcome_dm WHERE appeal_id=?', (self.appeal,))
        self.assertEqual(row['state'], 'pending')
        await self.db.execute("UPDATE private_strike_outcome_dm SET state='failed' WHERE appeal_id=?", (self.appeal,))
        msg = await self.service.resolve_outcome_dm('1', self.appeal, 'mark_resolved')
        self.assertIn('resolved', msg.lower())

    async def test_sent_or_pending_cannot_be_marked_resolved(self):
        await self.db.execute("UPDATE private_strike_outcome_dm SET state='sent' WHERE appeal_id=?", (self.appeal,))
        msg = await self.service.resolve_outcome_dm('1', self.appeal, 'mark_resolved')
        self.assertIn('only uncertain or failed', msg.lower())
        await self.db.execute("UPDATE private_strike_outcome_dm SET state='pending' WHERE appeal_id=?", (self.appeal,))
        msg = await self.service.resolve_outcome_dm('1', self.appeal, 'retry_failed')
        self.assertIn('only failed', msg.lower())

    async def test_list_outcome_dms(self):
        rows = await self.service.list_outcome_dms('1')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['state'], 'uncertain')
        self.assertEqual(rows[0]['appeal_id'], self.appeal)
