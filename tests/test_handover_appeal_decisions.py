import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.database import Database, now_epoch
from cogs.private_strikes import PrivateStrikeService


class AppealDecisionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'db.sqlite'))
        await self.db.init()
        self.bot = SimpleNamespace(db=self.db, fetch_user=AsyncMock())
        self.service = PrivateStrikeService(self.bot)
        await self.db.execute("INSERT INTO strike_settings(guild_id,maximum) VALUES('1',3)")
        self.strike = await self.db.execute("INSERT INTO staff_strikes(guild_id,user_id,issuer_id,amount,remaining,reason,issued_at,state) VALUES('1','10','20',2,2,'reason',?,'active')", (now_epoch(),))
        self.appeal = await self.db.execute("INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at) VALUES('1',?,'10','please review',?)", (self.strike, now_epoch()))

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_accept_removes_exact_strike_and_records_audit(self):
        result = await self.service.decide_appeal('1', self.appeal, '20', 'accepted', 'Agreed')
        self.assertEqual(result, 'decided')
        strike = await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?', (self.strike,))
        self.assertEqual((strike['state'], strike['remaining']), ('removed', 0))
        self.assertEqual((await self.db.fetchone('SELECT status FROM private_strike_appeals WHERE id=?', (self.appeal,)))['status'], 'accepted')
        self.assertEqual((await self.db.fetchone('SELECT amount FROM staff_strike_removals WHERE strike_id=?', (self.strike,)))['amount'], 2)
        self.assertEqual((await self.db.fetchone("SELECT kind FROM staff_strike_events WHERE strike_id=?", (self.strike,)))['kind'], 'removed')
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_outcome_dm'))['state'], 'pending')

    async def test_denial_preserves_strike(self):
        self.assertEqual(await self.service.decide_appeal('1', self.appeal, '20', 'denied', 'Not agreed'), 'decided')
        strike = await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?', (self.strike,))
        self.assertEqual((strike['state'], strike['remaining']), ('active', 2))
        self.assertEqual(await self.db.fetchall('SELECT * FROM staff_strike_removals'), [])

    async def test_concurrent_decisions_only_one_wins(self):
        results = await asyncio.gather(self.service.decide_appeal('1', self.appeal, '20', 'accepted', 'Yes'), self.service.decide_appeal('1', self.appeal, '21', 'denied', 'No'))
        self.assertEqual(results.count('decided'), 1)
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM private_strike_outcome_dm')), 1)

    async def test_failure_rolls_back_strike_and_decision(self):
        await self.db.execute("CREATE TRIGGER prevent_outcome BEFORE INSERT ON private_strike_outcome_dm BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with self.assertRaises(Exception):
            await self.service.decide_appeal('1', self.appeal, '20', 'accepted', 'Yes')
        self.assertEqual((await self.db.fetchone('SELECT state FROM staff_strikes WHERE id=?', (self.strike,)))['state'], 'active')
        self.assertEqual((await self.db.fetchone('SELECT status FROM private_strike_appeals WHERE id=?', (self.appeal,)))['status'], 'pending')
        self.assertEqual(await self.db.fetchall('SELECT * FROM staff_strike_removals'), [])

    async def test_wrong_guild_and_missing_active_strike_fail_closed(self):
        self.assertNotEqual(await self.service.decide_appeal('2', self.appeal, '20', 'accepted', 'Yes'), 'decided')
        await self.db.execute("UPDATE staff_strikes SET state='removed',remaining=0 WHERE id=?", (self.strike,))
        self.assertNotEqual(await self.service.decide_appeal('1', self.appeal, '20', 'accepted', 'Yes'), 'decided')
        self.assertEqual((await self.db.fetchone('SELECT status FROM private_strike_appeals WHERE id=?', (self.appeal,)))['status'], 'pending')

    async def test_ambiguous_dm_is_never_retried(self):
        await self.service.decide_appeal('1', self.appeal, '20', 'denied', 'No')
        user = SimpleNamespace(send=AsyncMock(side_effect=RuntimeError('response lost')))
        self.bot.fetch_user.return_value = user
        await self.service.flush_outcome_dm('1')
        await self.service.flush_outcome_dm('1')
        user.send.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_outcome_dm'))['state'], 'uncertain')

class DMAppealTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from unittest.mock import patch
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'db.sqlite'))
        await self.db.init()
        self.guild = SimpleNamespace(id=1, get_member=lambda n: SimpleNamespace(id=n), get_channel=lambda n: SimpleNamespace(id=n))
        self.bot = SimpleNamespace(db=self.db, get_guild=lambda n: self.guild if n == 1 else None)
        self.service = PrivateStrikeService(self.bot)
        self.service.flush = AsyncMock()
        self.patchers = [patch('cogs.private_strikes.safe_review_channel', AsyncMock(return_value=True)), patch('cogs.private_strikes.load_config', AsyncMock(return_value={}))]
        for p in self.patchers: p.start()
        await self.db.execute("INSERT INTO private_strike_settings(guild_id,channel_id) VALUES('1','9')")
        self.strike = await self.db.execute("INSERT INTO staff_strikes(guild_id,user_id,issuer_id,amount,remaining,reason,issued_at,state) VALUES('1','10','20',1,1,'reason',?,'active')", (now_epoch(),))

    async def asyncTearDown(self):
        for p in self.patchers: p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_submission_verifies_exact_owner_and_deduplicates(self):
        self.assertIn('No strike', await self.service.submit_dm_appeal(1, self.strike, 11, 'Not mine'))
        self.assertIn('saved', await self.service.submit_dm_appeal(1, self.strike, 10, 'Please review'))
        self.assertIn('already have', await self.service.submit_dm_appeal(1, self.strike, 10, 'Again'))
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM private_strike_appeals')), 1)

    async def test_unverified_channel_fails_closed(self):
        from unittest.mock import patch
        with patch('cogs.private_strikes.safe_review_channel', AsyncMock(return_value=False)):
            self.assertIn('No appeal was submitted', await self.service.submit_dm_appeal(1, self.strike, 10, 'Please review'))
        self.assertEqual(await self.db.fetchall('SELECT * FROM private_strike_appeals'), [])

    async def test_button_rejects_other_user_and_guild_context(self):
        from cogs.private_strikes import AppealFromDMButton
        button = AppealFromDMButton(1, self.strike, 10)
        response = SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock())
        interaction = SimpleNamespace(guild=None, user=SimpleNamespace(id=11), response=response)
        await button.callback(interaction)
        response.send_modal.assert_not_awaited()
        interaction.guild = self.guild
        interaction.user.id = 10
        await button.callback(interaction)
        response.send_modal.assert_not_awaited()
        interaction.guild = None
        await button.callback(interaction)
        response.send_modal.assert_awaited_once()
