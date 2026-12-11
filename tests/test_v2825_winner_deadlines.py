import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.database import Database, now_epoch, now_iso
from cogs.winner_deadlines import WinnerDeadlines


class WinnerDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1','60','winner','10','open',?)",(now_iso(),))
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        await self.db.execute("INSERT INTO winner_ticket_jobs(giveaway_id,winner_id,state,channel_id,updated_at) VALUES(?,'10','created','60',?)",(gid,now_iso()))
        self.tickets=SimpleNamespace(_close_locks={},close_ticket=AsyncMock())
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99),get_cog=lambda _:self.tickets)
        self.service=WinnerDeadlines(self.bot)
        self.guild=SimpleNamespace(id=1,me=SimpleNamespace(id=99))
        self.channel=SimpleNamespace(id=60,send=AsyncMock(return_value=SimpleNamespace(id=80,created_at=datetime.fromtimestamp(110,timezone.utc))),fetch_message=AsyncMock())
        self.actor=SimpleNamespace(id=20)

    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()

    async def test_start_once_and_target_only_winner(self):
        with patch('cogs.winner_deadlines.now_epoch',return_value=100):
            result=await self.service.start(self.guild,self.channel,self.actor)
            result2=await self.service.start(self.guild,self.channel,self.actor)
        self.assertIn('started',result);self.assertIn('already active',result2)
        row=await self.db.fetchone('SELECT * FROM winner_ticket_deadlines')
        self.assertEqual((row['state'],row['due_at'],row['notice_message_id']),('active',7310,'80'))
        self.channel.send.assert_awaited_once()
        kwargs=self.channel.send.await_args.kwargs
        self.assertEqual(kwargs['content'],'<@10>')
        self.assertEqual([x.id for x in kwargs['allowed_mentions'].users],[10])
        self.assertFalse(kwargs['allowed_mentions'].roles)

    async def test_real_created_jobs_only_and_excludes_tests_and_recreations(self):
        for column in ('is_test','reopened_manager_only'):
            await self.db.execute(f'UPDATE tickets SET {column}=1 WHERE id=?',(self.tid,))
            self.assertIsNone(await self.service.eligible(1,60))
            await self.db.execute(f'UPDATE tickets SET {column}=0 WHERE id=?',(self.tid,))
        await self.db.execute("UPDATE winner_ticket_jobs SET state='creating'")
        self.assertIsNone(await self.service.eligible(1,60))
        await self.db.execute("UPDATE winner_ticket_jobs SET state='created'")
        await self.db.execute("UPDATE giveaways SET guild_id='2'")
        self.assertIsNone(await self.service.eligible(1,60))
        self.channel.send.assert_not_awaited()

    async def test_uncertain_notice_requires_verified_recovery(self):
        self.channel.send.side_effect=RuntimeError('network ambiguity')
        with patch('cogs.winner_deadlines.now_epoch',return_value=100):
            result=await self.service.start(self.guild,self.channel,self.actor)
        row=await self.db.fetchone('SELECT * FROM winner_ticket_deadlines')
        self.assertIn('NOT started',result);self.assertEqual(row['state'],'uncertain')
        notice=self.channel.send.await_args.kwargs
        message=SimpleNamespace(id=80,author=SimpleNamespace(id=99),content=notice['content'],embeds=[notice['embed']],created_at=datetime.fromtimestamp(110,timezone.utc))
        self.channel.fetch_message.return_value=message
        message.author.id=98
        self.assertIn('does not match',await self.service.resolve(self.guild,self.channel,row['id'],80))
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'uncertain')
        message.author.id=99
        self.assertIn('verified',await self.service.resolve(self.guild,self.channel,row['id'],80))
        row=await self.db.fetchone('SELECT * FROM winner_ticket_deadlines')
        self.assertEqual((row['state'],row['due_at'],row['notice_message_id']),('active',7310,'80'))

    async def test_cancel_uncertain_explicitly_without_sending_again(self):
        self.channel.send.side_effect=RuntimeError('uncertain')
        await self.service.start(self.guild,self.channel,self.actor)
        row=await self.db.fetchone('SELECT * FROM winner_ticket_deadlines')
        result=await self.service.resolve(self.guild,self.channel,row['id'],cancel=True)
        self.assertIn('not active',result)
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'cancelled')
        self.channel.send.assert_awaited_once()

    async def test_due_worker_only_queues_active_or_expired(self):
        self.bot.get_guild=lambda _:self.guild
        self.guild.get_channel=lambda _:self.channel
        await self.service.start(self.guild,self.channel,self.actor)
        await self.db.execute('UPDATE winner_ticket_deadlines SET due_at=?',(now_epoch()-1,))
        await self.service.run_due()
        self.assertEqual(self.tickets.close_ticket.await_args.kwargs['expected_deadline_id'],1)
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'expired')
        await self.db.execute("UPDATE winner_ticket_deadlines SET state='uncertain'")
        self.tickets.close_ticket.reset_mock();await self.service.run_due()
        self.tickets.close_ticket.assert_not_awaited()

    async def test_unavailable_early_deadlines_do_not_starve_later_tickets(self):
        await self.insert_deadline(due=100)
        giveaway=(await self.db.fetchone('SELECT id FROM giveaways'))['id']
        for i in range(51):
            uid=str(1000+i);cid=str(2000+i)
            tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1',?,'winner',?,'open',?)",(cid,uid,now_iso()))
            await self.db.execute("INSERT INTO winner_ticket_jobs(giveaway_id,winner_id,state,channel_id,updated_at) VALUES(?,?,'created',?,?)",(giveaway,uid,cid,now_iso()))
            await self.db.execute("INSERT INTO winner_ticket_deadlines(guild_id,ticket_id,channel_id,winner_id,started_by,requested_at,due_at,state) VALUES('1',?,?,?,'20',1,100,'active')",(tid,cid,uid))
        available=SimpleNamespace(id=2050)
        self.bot.get_guild=lambda _:self.guild
        self.guild.get_channel=lambda cid:available if cid==2050 else None
        await self.service.run_due();self.tickets.close_ticket.assert_not_awaited()
        await self.service.run_due();self.tickets.close_ticket.assert_awaited_once()
        self.assertEqual(self.tickets.close_ticket.await_args.args[1].id,2050)
        self.tickets.close_ticket.reset_mock()
        # A completed pass wraps; old unavailable rows remain retryable.
        await self.service.run_due();self.tickets.close_ticket.assert_not_awaited()
        await self.service.run_due();self.tickets.close_ticket.assert_awaited_once()

    async def test_restart_marks_inflight_notice_uncertain(self):
        await self.insert_deadline(state='notifying',due=100)
        self.bot.wait_until_ready=AsyncMock(side_effect=asyncio.Event().wait)
        await self.service.cog_load()
        try:
            row=await self.db.fetchone('SELECT state FROM winner_ticket_deadlines')
            self.assertEqual(row['state'],'uncertain')
        finally:
            await self.service.cog_unload()

    async def test_due_is_recorded_even_if_guild_or_channel_unavailable(self):
        self.bot.get_guild=lambda _:None
        await self.service.start(self.guild,self.channel,self.actor)
        await self.db.execute('UPDATE winner_ticket_deadlines SET due_at=?',(now_epoch()-1,))
        await self.service.run_due()
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'expired')
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'open')
        self.tickets.close_ticket.assert_not_awaited()

    async def insert_deadline(self,state='active',due=100):
        return await self.db.execute("""INSERT INTO winner_ticket_deadlines(guild_id,ticket_id,channel_id,winner_id,started_by,requested_at,due_at,state)
           VALUES('1',?,'60','10','20',1,?,?)""",(self.tid,due,state))

    async def close(self,at):
        return await self.db.close_ticket_record(self.tid,'1',at,('closed',now_iso(),'20',None,None,None,'ok','20'))

    async def test_closure_start_time_controls_outcome_despite_slow_transcript(self):
        await self.insert_deadline(due=100)
        self.assertTrue(await self.close(99))
        row=await self.db.fetchone('SELECT * FROM winner_ticket_deadlines')
        self.assertEqual((row['state'],row['closed_at']),('completed',99))
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'closed')

    async def test_at_or_after_due_is_ineligible_and_expired_stays_expired(self):
        for state,at in [('active',100),('expired',99)]:
            await self.db.execute("UPDATE tickets SET status='open' WHERE id=?",(self.tid,))
            await self.db.execute('DELETE FROM winner_ticket_deadlines')
            await self.insert_deadline(state=state,due=100)
            await self.close(at)
            self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'expired')

    async def test_cancel_uncertain_automatically_if_ticket_closes(self):
        await self.insert_deadline(state='uncertain',due=100)
        await self.close(10)
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'cancelled')

    async def test_ticket_and_deadline_rollback_together(self):
        await self.insert_deadline(due=100)
        await self.db.execute("CREATE TRIGGER fail_closure BEFORE UPDATE OF status ON tickets WHEN NEW.status='closed' BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(Exception):await self.close(99)
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'active')
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'open')

    async def test_reopen_allows_a_new_record_without_erasing_history(self):
        await self.insert_deadline(due=100);await self.close(99)
        await self.db.execute("UPDATE tickets SET status='open' WHERE id=?",(self.tid,))
        await self.insert_deadline(due=200)
        self.assertEqual([r['state'] for r in await self.db.fetchall('SELECT state FROM winner_ticket_deadlines ORDER BY id')],['completed','active'])

    async def make_real_tickets(self):
        from cogs.tickets import Tickets
        from core.config_store import DEFAULT_CONFIG
        from copy import deepcopy
        self.bot.log_event=AsyncMock()
        cog=Tickets(self.bot)
        cog._upload_transcript_to_channel=AsyncMock(return_value=None)
        cog.winner_ticket_host=AsyncMock(return_value=None)
        self.guild.default_role=object();self.guild.me=None
        self.guild.get_member=lambda _:None;self.guild.get_role=lambda _:None;self.guild.roles=[]
        self.channel.name='winner';self.channel.topic=None;self.channel.overwrites={};self.channel.edit=AsyncMock()
        return cog,deepcopy(DEFAULT_CONFIG)

    async def test_normal_close_holding_lock_before_due_wins_race(self):
        cog,cfg=await self.make_real_tickets()
        await self.insert_deadline(due=100)
        entered=asyncio.Event();release=asyncio.Event();clock=[99]
        async def transcript(*args,**kwargs):
            entered.set();await release.wait();return ('',None,'ok')
        cog.generate_transcript=transcript
        with patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.now_epoch',side_effect=lambda:clock[0]):
            normal=asyncio.create_task(cog.close_ticket(self.guild,self.channel,SimpleNamespace(id=20)))
            await entered.wait();clock[0]=101
            expiry=asyncio.create_task(cog.close_ticket(self.guild,self.channel,SimpleNamespace(id=99),expected_deadline_id=1))
            await asyncio.sleep(0);release.set()
            await asyncio.gather(normal,expiry)
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'completed')
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'closed')

    async def test_expiry_failure_is_durable_and_retried_without_becoming_completed(self):
        cog,cfg=await self.make_real_tickets()
        await self.insert_deadline(due=100)
        cog.generate_transcript=AsyncMock(side_effect=RuntimeError('transcript failure'))
        with patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.now_epoch',return_value=101):
            with self.assertRaises(RuntimeError):
                await cog.close_ticket(self.guild,self.channel,SimpleNamespace(id=99),expected_deadline_id=1)
            self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'expired')
            self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'open')
            cog.generate_transcript=AsyncMock(return_value=('',None,'ok'))
            await cog.close_ticket(self.guild,self.channel,SimpleNamespace(id=99),expected_deadline_id=1)
        row=await self.db.fetchone('SELECT state,closed_at FROM winner_ticket_deadlines')
        self.assertEqual((row['state'],row['closed_at']),('expired',101))
        self.assertIsNone((await self.db.fetchone('SELECT last_error FROM winner_ticket_deadlines'))['last_error'])
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'closed')

    async def make_archive_review(self):
        import discord
        await self.insert_deadline(due=100);await self.close(101)
        self.guild.chunked=True;self.guild.owner_id=500;self.guild.default_role=SimpleNamespace(id=1)
        winner=SimpleNamespace(id=10,guild_permissions=SimpleNamespace(administrator=False),roles=[])
        self.guild.fetch_member=AsyncMock(return_value=winner)
        class Channel:
            def __init__(self,guild):
                self.id=60;self.guild=guild;self.name='closed-winner';self.topic='[CLOSED] Prize';self.category_id=50;self.overwrites={'r:1':[0,1024]}
                children=[SimpleNamespace(custom_id='ticket:reopen'),SimpleNamespace(custom_id='ticket:delete')]
                self.message=SimpleNamespace(author=SimpleNamespace(id=99),embeds=[discord.Embed(title=f'🔒 Ticket #{self.tid} closed')],components=[SimpleNamespace(children=children)])
                self.fetch_message=AsyncMock(return_value=self.message);self.edit=AsyncMock();self.send=AsyncMock()
            def permissions_for(self,obj):return SimpleNamespace(view_channel=obj.id!=1,manage_channels=True,send_messages=False)
        Channel.tid=self.tid
        channel=Channel(self.guild);self.guild.fetch_channel=AsyncMock(return_value=channel)
        return channel

    async def test_archive_review_verifies_and_audits_without_mutating_discord(self):
        channel=await self.make_archive_review()
        await self.db.execute("""INSERT INTO winner_deadline_archive_jobs(deadline_id,guild_id,ticket_id,channel_id,category_id,ticket_closed_at,
            before_name,before_overwrites,after_name,after_overwrites,host_id,state,updated_at)
            SELECT 1,'1',id,'60','50',closed_at,'winner','{}','closed-winner','{}','20','controls_uncertain',1 FROM tickets WHERE id=?""",(self.tid,))
        with patch('cogs.winner_deadlines.discord.TextChannel',type(channel)),patch('cogs.winner_deadlines.snapshot',lambda x:x), \
             patch('cogs.winner_deadlines.winner_changes_safe',return_value=True),patch('cogs.winner_deadlines.winner_high_roles',return_value=[]), \
             patch('cogs.winner_deadlines.load_config',AsyncMock(return_value={})):
            result=await self.service.resolve_archive(self.guild,channel,1,123,20)
        self.assertIn('verified and audited',result)
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_deadline_archive_jobs'))['state'],'resolved')
        self.assertIsNone((await self.db.fetchone('SELECT last_error FROM winner_ticket_deadlines'))['last_error'])
        audit=await self.db.fetchone('SELECT * FROM winner_deadline_archive_audit')
        self.assertEqual((audit['actor_id'],audit['control_message_id']),('20','123'))
        channel.edit.assert_not_awaited();channel.send.assert_not_awaited()

    async def test_archive_review_rejects_wrong_controls_and_rolls_back_audit_failure(self):
        channel=await self.make_archive_review();channel.message.author.id=77
        with patch('cogs.winner_deadlines.discord.TextChannel',type(channel)),patch('cogs.winner_deadlines.snapshot',lambda x:x), \
             patch('cogs.winner_deadlines.winner_changes_safe',return_value=True),patch('cogs.winner_deadlines.winner_high_roles',return_value=[]), \
             patch('cogs.winner_deadlines.load_config',AsyncMock(return_value={})):
            self.assertIn('not a verified',await self.service.resolve_archive(self.guild,channel,1,123,20))
            channel.message.author.id=99
            await self.db.execute("CREATE TRIGGER fail_archive_audit BEFORE INSERT ON winner_deadline_archive_audit BEGIN SELECT RAISE(ABORT,'injected'); END")
            with self.assertRaises(Exception):await self.service.resolve_archive(self.guild,channel,1,123,20)
        self.assertIsNotNone((await self.db.fetchone('SELECT last_error FROM winner_ticket_deadlines'))['last_error'])
        self.assertEqual(await self.db.fetchall('SELECT * FROM winner_deadline_archive_audit'),[])

    async def test_archive_review_rejects_unsafe_permissions_and_accepts_reposted_controls(self):
        channel=await self.make_archive_review()
        channel.message.embeds[0].title='Ticket controls'
        with patch('cogs.winner_deadlines.discord.TextChannel',type(channel)),patch('cogs.winner_deadlines.snapshot',lambda x:x), \
             patch('cogs.winner_deadlines.winner_changes_safe',side_effect=[False,True,True]),patch('cogs.winner_deadlines.winner_high_roles',return_value=[]), \
             patch('cogs.winner_deadlines.load_config',AsyncMock(return_value={})):
            self.assertIn('cannot be verified',await self.service.resolve_archive(self.guild,channel,1,123,20))
            self.assertIn('verified and audited',await self.service.resolve_archive(self.guild,channel,1,123,20))
        channel.send.assert_not_awaited()

    async def test_archive_review_rejects_reopened_ticket(self):
        channel=await self.make_archive_review()
        await self.db.execute("INSERT INTO ticket_status_history(guild_id,ticket_id,action,occurred_at) VALUES('1',?,'reopened','2026-01-01 00:00:00 UTC')",(self.tid,))
        self.assertIn('reopened since',await self.service.resolve_archive(self.guild,channel,1,123,20))
        channel.edit.assert_not_awaited()

    async def test_preclose_snapshot_preserves_uncached_role_target_type(self):
        import json,discord
        cog,cfg=await self.make_real_tickets()
        cog.generate_transcript=AsyncMock(return_value=('',None,'ok'))
        self.channel.overwrites={discord.Object(id=77,type=discord.Role):discord.PermissionOverwrite(view_channel=True)}
        with patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)):
            await cog.close_ticket(self.guild,self.channel,SimpleNamespace(id=20))
        snapshot=await self.db.fetchone('SELECT overwrites_json FROM ticket_reopen_snapshots WHERE ticket_id=?',(self.tid,))
        self.assertEqual(json.loads(snapshot['overwrites_json'])[0]['type'],'role')

    async def test_archive_failure_after_expiry_stays_visible_for_manual_review(self):
        import discord
        cog,cfg=await self.make_real_tickets()
        await self.insert_deadline(due=100)
        cog.generate_transcript=AsyncMock(return_value=('',None,'ok'))
        self.channel.edit.side_effect=discord.HTTPException(SimpleNamespace(status=403,reason='Forbidden'),{'message':'no permission','code':0})
        with patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.now_epoch',return_value=101):
            result=await cog.close_ticket(self.guild,self.channel,SimpleNamespace(id=99),expected_deadline_id=1)
        self.assertIn('archiving',result)
        row=await self.db.fetchone('SELECT state,last_error FROM winner_ticket_deadlines')
        self.assertEqual((row['state'],row['last_error']),('expired','Archive not yet confirmed'))
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'closed')
