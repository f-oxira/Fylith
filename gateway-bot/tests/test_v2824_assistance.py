import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.database import Database, now_iso, now_epoch
from cogs.ticket_assistance import TicketAssistance


class TicketAssistanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.dm=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=44)))
        self.user=SimpleNamespace(create_dm=AsyncMock(return_value=self.dm))
        self.guild=SimpleNamespace(id=1,name='Test server')
        self.private=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=55)))
        self.guild.get_channel=lambda _:self.private
        tickets=SimpleNamespace(_close_locks={})
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda _:self.guild,get_cog=lambda _:tickets,get_user=lambda _:self.user)
        self.service=TicketAssistance(self.bot)
        self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1','60','winner','10','open',?)",(now_iso(),))
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        await self.db.execute("INSERT INTO winner_ticket_jobs(giveaway_id,winner_id,state,channel_id,updated_at) VALUES(?,'10','created','60',?)",(gid,now_iso()))
        await self.db.execute("INSERT INTO ticket_assistance_settings(guild_id,escalation_channel_id,winner_reminder_seconds,winner_enabled_at) VALUES('1','9',60,?)",(now_epoch()-100,))
        self.patches=[patch('cogs.ticket_assistance.load_config',AsyncMock(return_value={})),patch('cogs.ticket_assistance.safe_review_channel',AsyncMock(return_value=True))]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in reversed(self.patches):p.stop()
        await self.db.close();self.tmp.cleanup()
    async def test_winner_reminders_off_by_default_and_queued_once(self):
        s=dict(await self.db.fetchone("SELECT * FROM ticket_assistance_settings WHERE guild_id='1'"))
        s['winner_reminder_seconds']=0
        await self.service.queue_winners(s)
        self.assertEqual(await self.db.fetchall('SELECT * FROM winner_claim_notices'),[])
        s['winner_reminder_seconds']=60
        await self.service.queue_winners(s);await self.service.queue_winners(s)
        rows=await self.db.fetchall('SELECT * FROM winner_claim_notices')
        self.assertEqual(len(rows),1)
        self.assertGreaterEqual(rows[0]['due_at'],now_epoch()+58)
        await self.db.execute('UPDATE winner_claim_notices SET due_at=?',(now_epoch()-1,))
        await self.service.flush('1');await self.service.flush('1')
        self.dm.send.assert_awaited_once()
        embed=self.dm.send.await_args.kwargs['embed']
        self.assertIn('does not change your prize',embed.description)
        self.assertFalse(self.dm.send.await_args.kwargs['allowed_mentions'].users)
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(ticket['status'],'open')
    async def test_closed_winner_ticket_never_reminded(self):
        s=await self.db.fetchone('SELECT * FROM ticket_assistance_settings')
        await self.service.queue_winners(s)
        await self.db.execute('UPDATE winner_claim_notices SET due_at=?',(now_epoch()-1,))
        await self.db.execute("UPDATE tickets SET status='closed' WHERE id=?",(self.tid,))
        await self.service.flush('1')
        self.dm.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_claim_notices'))['state'],'cancelled')
    async def test_manager_only_recreation_and_test_tickets_never_remind(self):
        s=await self.db.fetchone('SELECT * FROM ticket_assistance_settings')
        for column in ('reopened_manager_only','is_test'):
            await self.db.execute(f'UPDATE tickets SET {column}=1 WHERE id=?',(self.tid,))
            await self.service.queue_winners(s)
            self.assertEqual(await self.db.fetchall('SELECT * FROM winner_claim_notices'),[])
            await self.db.execute(f'UPDATE tickets SET {column}=0 WHERE id=?',(self.tid,))
        await self.service.queue_winners(s)
        await self.db.execute('UPDATE winner_claim_notices SET due_at=?',(now_epoch()-1,))
        await self.db.execute('UPDATE tickets SET reopened_manager_only=1 WHERE id=?',(self.tid,))
        await self.service.flush('1')
        self.dm.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_claim_notices'))['state'],'cancelled')
    async def test_winner_reminder_rejects_cross_guild_giveaway_mapping(self):
        settings=await self.db.fetchone('SELECT * FROM ticket_assistance_settings')
        await self.db.execute("UPDATE giveaways SET guild_id='2'")
        await self.service.queue_winners(settings)
        self.assertEqual(await self.db.fetchall('SELECT * FROM winner_claim_notices'),[])
        await self.db.execute("UPDATE giveaways SET guild_id='1'")
        await self.service.queue_winners(settings)
        await self.db.execute('UPDATE winner_claim_notices SET due_at=?',(now_epoch()-1,))
        await self.db.execute("UPDATE giveaways SET guild_id='2'")
        await self.service.flush('1')
        self.dm.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_claim_notices'))['state'],'cancelled')

    async def test_unconfirmed_escalation_never_retries(self):
        await self.db.execute("INSERT INTO ticket_escalations(guild_id,ticket_id,requester_id,reason,created_at,channel_id) VALUES('1',?,'20','private reason',?,'9')",(self.tid,now_epoch()))
        self.private.send.side_effect=RuntimeError('lost response')
        await self.service.flush('1');await self.service.flush('1')
        self.private.send.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT state FROM ticket_escalations'))['state'],'uncertain')
    async def test_old_unavailable_escalations_do_not_starve_new_escalations(self):
        for _ in range(50):
            await self.db.execute("INSERT INTO ticket_escalations(guild_id,ticket_id,requester_id,reason,created_at,channel_id) VALUES('1',?,'20','old',?,'8')",(self.tid,now_epoch()))
        new=await self.db.execute("INSERT INTO ticket_escalations(guild_id,ticket_id,requester_id,reason,created_at,channel_id) VALUES('1',?,'20','new',?,'9')",(self.tid,now_epoch()))
        await self.service.flush('1');self.private.send.assert_not_awaited()
        await self.service.flush('1');self.private.send.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT state FROM ticket_escalations WHERE id=?',(new,)))['state'],'sent')
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM ticket_escalations WHERE state='pending'")),50)

    async def test_escalation_never_sends_to_unsafe_channel(self):
        await self.db.execute("INSERT INTO ticket_escalations(guild_id,ticket_id,requester_id,reason,created_at,channel_id) VALUES('1',?,'20','private reason',?,'9')",(self.tid,now_epoch()))
        with patch('cogs.ticket_assistance.safe_review_channel',AsyncMock(return_value=False)):
            await self.service.flush('1')
        self.private.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM ticket_escalations'))['state'],'pending')
