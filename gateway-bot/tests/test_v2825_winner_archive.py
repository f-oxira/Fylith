import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord

from core.database import Database, now_iso
from core.winner_archive_service import WinnerArchive
from cogs.winner_deadlines import WinnerDeadlines


class Channel:
    def __init__(self,guild,before):
        self.guild=guild;self.id=60;self.category_id=50;self.name='winner';self.topic='active';self.overwrites=before.copy()
        self.edit=AsyncMock(side_effect=self.do_edit);self.send=AsyncMock(return_value=SimpleNamespace(id=77))
    async def do_edit(self,name,topic,overwrites,**kwargs):
        self.name=name;self.topic=topic;self.overwrites=overwrites
    def permissions_for(self,member):return SimpleNamespace(view_channel=True,manage_channels=True)


class WinnerArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1','60','winner','10','open',?)",(now_iso(),))
        gw=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        await self.db.execute("INSERT INTO winner_ticket_jobs(giveaway_id,winner_id,state,channel_id,updated_at) VALUES(?,'10','created','60',?)",(gw,now_iso()))
        await self.db.execute("INSERT INTO winner_ticket_deadlines(guild_id,ticket_id,channel_id,winner_id,started_by,requested_at,due_at,state) VALUES('1',?,'60','10','20',1,100,'active')",(self.tid,))
        self.before={'r:1':[0,1024],'m:10':[3072,0]};self.after={'r:1':[0,1024],'m:10':[1024,2048]}
        self.plan={'category_id':'50','before_name':'winner','before_topic':'active','before_overwrites':self.before,
                   'after_name':'closed-winner','after_topic':'[CLOSED] gift','after_overwrites':self.after,'host_id':'20'}
        self.guild=SimpleNamespace(id=1,chunked=True,me=SimpleNamespace(id=9));self.channel=Channel(self.guild,self.before)
        self.guild.fetch_channel=AsyncMock(return_value=self.channel)
        self.tickets=SimpleNamespace(_close_locks={});self.bot=SimpleNamespace(db=self.db,get_cog=lambda _:self.tickets,get_guild=lambda _:self.guild)
        self.archive=WinnerArchive(self.bot)
        self.patches=[patch('core.winner_archive_service.discord.TextChannel',Channel),patch('core.winner_archive_service.snapshot',lambda x:x),
            patch('core.winner_archive_service.decode',lambda guild,raw:json.loads(raw)),patch('core.winner_archive_service.winner_high_roles',return_value=[]),
            patch('core.winner_archive_service.winner_changes_safe',return_value=True),patch('core.winner_archive_service.load_config',AsyncMock(return_value={}))]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in reversed(self.patches):p.stop()
        await self.db.close();self.tmp.cleanup()
    async def close(self):
        return await self.db.close_ticket_record(self.tid,'1',101,('closed',now_iso(),'20',None,None,None,'ok','20'),archive_plan=self.plan)
    async def job(self):return await self.db.fetchone('SELECT * FROM winner_deadline_archive_jobs WHERE deadline_id=1')
    async def test_real_close_persists_plan_then_worker_recovers_failed_edit(self):
        from cogs.tickets import Tickets
        from core.config_store import DEFAULT_CONFIG
        from core.category_refresh import snapshot as real_snapshot, decode as real_decode
        from copy import deepcopy
        class Role:
            def __init__(self,id):self.id=id;self.position=0;self.permissions=discord.Permissions.none()
        class Member:
            def __init__(self,id):self.id=id;self.name='user'+str(id);self.roles=[]
        default=Role(1);botmember=Member(9);winner=Member(10);host=Member(20)
        self.guild.default_role=default;self.guild.me=botmember;self.guild.roles=[default];self.guild.members=[botmember,winner,host]
        self.guild.get_role=lambda id:default if id==1 else None
        self.guild.get_member=lambda id:{9:botmember,10:winner,20:host}.get(id)
        self.channel.overwrites={default:discord.PermissionOverwrite(view_channel=False),winner:discord.PermissionOverwrite(view_channel=True,send_messages=True)}
        self.channel.edit.side_effect=discord.HTTPException(SimpleNamespace(status=500,reason='error',headers={}), 'lost')
        self.bot.log_event=AsyncMock();self.bot.user=SimpleNamespace(id=9)
        tickets=Tickets(self.bot);tickets.generate_transcript=AsyncMock(return_value=('',None,'ok'));tickets._upload_transcript_to_channel=AsyncMock(return_value=None)
        self.bot.get_cog=lambda _:tickets
        cfg=deepcopy(DEFAULT_CONFIG)
        with patch('discord.Role',Role),patch('core.winner_archive_service.snapshot',real_snapshot),patch('core.winner_archive_service.decode',real_decode), \
             patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.now_epoch',return_value=101):
            result=await tickets.close_ticket(self.guild,self.channel,host,expected_deadline_id=1)
            self.assertIn('unconfirmed',result)
            self.assertEqual((await self.job())['state'],'applying')
            self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'closed')
            self.channel.edit.side_effect=self.channel.do_edit
            await WinnerDeadlines(self.bot).run_archives()
        self.assertEqual((await self.job())['state'],'complete')
        self.assertEqual(self.channel.edit.await_count,2);self.channel.send.assert_awaited_once()
        self.assertIsNone((await self.db.fetchone('SELECT last_error FROM winner_ticket_deadlines'))['last_error'])

    async def test_close_and_recovery_plan_are_atomic(self):
        await self.db.execute("CREATE TRIGGER fail_archive_job BEFORE INSERT ON winner_deadline_archive_jobs BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.close()
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets'))['status'],'open')
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_ticket_deadlines'))['state'],'active')
        self.assertIsNone(await self.job())
    async def test_safe_unchanged_channel_is_archived_once_and_audited_in_job(self):
        self.assertTrue(await self.close())
        self.assertEqual(await self.archive.resume(self.guild,1),'complete')
        self.assertEqual((await self.job())['state'],'complete')
        self.assertEqual((await self.job())['control_message_id'],'77')
        self.assertIsNone((await self.db.fetchone('SELECT last_error FROM winner_ticket_deadlines'))['last_error'])
        self.assertEqual(self.channel.name,'closed-winner');self.assertEqual(self.channel.overwrites,self.after)
        self.channel.edit.assert_awaited_once();self.channel.send.assert_awaited_once()
        self.assertEqual(self.channel.send.await_args.kwargs['embed'].footer.text,'Winner deadline archive #1')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')
    async def test_lost_edit_response_observes_after_and_does_not_edit_twice(self):
        await self.close()
        async def lost(**kw):
            await self.channel.do_edit(**kw)
            raise discord.HTTPException(SimpleNamespace(status=500,reason='error',headers={}), 'lost')
        self.channel.edit.side_effect=lost
        self.assertEqual(await self.archive.resume(self.guild,1),'unavailable')
        self.assertEqual((await self.job())['state'],'applying')
        self.channel.edit.side_effect=self.channel.do_edit
        self.assertEqual(await self.archive.resume(self.guild,1),'complete')
        self.channel.edit.assert_awaited_once();self.channel.send.assert_awaited_once()
    async def test_failed_edit_before_application_can_be_retried(self):
        await self.close()
        self.channel.edit.side_effect=discord.HTTPException(SimpleNamespace(status=500,reason='error',headers={}), 'lost')
        self.assertEqual(await self.archive.resume(self.guild,1),'unavailable')
        self.channel.edit.side_effect=self.channel.do_edit
        self.assertEqual(await self.archive.resume(self.guild,1),'complete')
        self.assertEqual(self.channel.edit.await_count,2);self.channel.send.assert_awaited_once()
    async def test_external_edit_pauses_instead_of_overwriting(self):
        await self.close();self.channel.overwrites={'m:33':[1024,0]}
        self.assertEqual(await self.archive.resume(self.guild,1),'paused')
        self.assertEqual((await self.job())['state'],'paused')
        self.channel.edit.assert_not_awaited();self.channel.send.assert_not_awaited()
    async def test_uncertain_controls_never_blindly_resend(self):
        await self.close();self.channel.send.side_effect=RuntimeError('lost reply')
        self.assertEqual(await self.archive.resume(self.guild,1),'uncertain')
        self.assertEqual((await self.job())['state'],'controls_uncertain')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')
        self.channel.send.assert_awaited_once()
        self.assertIsNotNone((await self.db.fetchone('SELECT last_error FROM winner_ticket_deadlines'))['last_error'])
    async def test_permission_change_after_controls_leaves_uncertain_without_resend(self):
        await self.close()
        async def send(**kwargs):
            self.channel.overwrites={'m:33':[1024,0]};return SimpleNamespace(id=77)
        self.channel.send.side_effect=send
        self.assertEqual(await self.archive.resume(self.guild,1),'uncertain')
        self.assertEqual((await self.job())['state'],'controls_uncertain')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')
        self.channel.send.assert_awaited_once()

    async def test_failed_completion_transaction_quarantines_controls(self):
        await self.close()
        await self.db.execute("CREATE TRIGGER fail_archive_done BEFORE UPDATE OF state ON winner_deadline_archive_jobs WHEN NEW.state='complete' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.archive.resume(self.guild,1)
        self.assertEqual((await self.job())['state'],'controls_uncertain')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')
        self.channel.send.assert_awaited_once()

    async def test_restart_quarantines_inflight_controls(self):
        await self.close();await self.db.execute("UPDATE winner_deadline_archive_jobs SET state='sending_controls'")
        service=WinnerDeadlines(self.bot);self.bot.wait_until_ready=AsyncMock(side_effect=asyncio.Event().wait)
        await service.cog_load()
        try:self.assertEqual((await self.job())['state'],'controls_uncertain')
        finally:await service.cog_unload()
    async def test_reopen_cancels_pending_recovery_atomically(self):
        await self.close();await self.db.reopen_ticket_record('1',self.tid,'10','20')
        self.assertEqual((await self.job())['state'],'cancelled')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')
        self.channel.edit.assert_not_awaited()
    async def test_recreation_cancels_recovery_and_moves_mapping_atomically(self):
        await self.close()
        await self.db.finish_ticket_recreation('1',self.tid,'60','61','50','20')
        self.assertEqual((await self.job())['state'],'cancelled')
        self.assertEqual((await self.db.fetchone('SELECT channel_id FROM tickets'))['channel_id'],'61')
        self.assertEqual((await self.db.fetchone('SELECT channel_id FROM winner_ticket_jobs'))['channel_id'],'61')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')
        self.channel.edit.assert_not_awaited()

    async def test_changed_host_mapping_pauses(self):
        await self.close();await self.db.execute("UPDATE giveaways SET host_id='30'")
        self.assertEqual(await self.archive.resume(self.guild,1),'paused')
        self.channel.edit.assert_not_awaited()
    async def test_winner_write_permission_blocks_before_edit(self):
        self.plan['after_overwrites']={'r:1':[0,1024],'m:10':[3072,0]}
        await self.close();self.assertEqual(await self.archive.resume(self.guild,1),'paused')
        self.channel.edit.assert_not_awaited()
    async def test_manager_pause_stops_worker_and_allows_manual_controls(self):
        from cogs.tickets import Tickets,TicketGroup
        await self.close()
        tickets=Tickets(self.bot);self.bot.get_cog=lambda _:tickets
        interaction=SimpleNamespace(user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        tickets._ticket_or_error=AsyncMock(return_value=(await self.db.fetchone('SELECT * FROM tickets'),self.guild,self.channel))
        group=TicketGroup(name='ticket',description='test',cog=tickets)
        service=WinnerDeadlines(self.bot)
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.is_manager_plus',return_value=True),patch('cogs.tickets.load_config',AsyncMock(return_value={})):
            await group.controls.callback(group,interaction)
            self.channel.send.assert_not_awaited()
            self.assertIn('still in progress',interaction.followup.send.await_args.args[0])
            self.assertIn('paused and audited',await service.pause_archive(self.guild,self.channel,1,20))
            await group.controls.callback(group,interaction)
        self.channel.send.assert_awaited_once()
        self.assertEqual((await self.job())['state'],'paused')
        self.assertEqual((await self.db.fetchone('SELECT actor_id FROM winner_deadline_archive_actions'))['actor_id'],'20')
        self.assertEqual(await self.archive.resume(self.guild,1),'not-ready')

    async def test_unavailable_jobs_do_not_starve_later_archive(self):
        await self.db.execute('UPDATE winner_ticket_deadlines SET id=52 WHERE id=1')
        await self.close()
        for ident in range(1,51):
            await self.db.execute("""INSERT INTO winner_deadline_archive_jobs(deadline_id,guild_id,ticket_id,channel_id,category_id,ticket_closed_at,
                before_name,before_topic,before_overwrites,after_name,after_topic,after_overwrites,host_id,state,updated_at)
                SELECT ?, '404',ticket_id,channel_id,category_id,ticket_closed_at,before_name,before_topic,before_overwrites,
                after_name,after_topic,after_overwrites,host_id,'pending',updated_at FROM winner_deadline_archive_jobs WHERE deadline_id=52""",(ident,))
        self.bot.get_guild=lambda ident:self.guild if ident==1 else None
        worker=WinnerDeadlines(self.bot)
        await worker.run_archives()
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_deadline_archive_jobs WHERE deadline_id=52'))['state'],'pending')
        await worker.run_archives()
        self.assertEqual((await self.db.fetchone('SELECT state FROM winner_deadline_archive_jobs WHERE deadline_id=52'))['state'],'complete')

    async def test_emergency_mode_leaves_job_for_later(self):
        await self.close();self.bot.runtime=SimpleNamespace(emergency=True)
        self.assertEqual(await self.archive.resume(self.guild,1),'unavailable')
        self.assertEqual((await self.job())['state'],'pending');self.channel.edit.assert_not_awaited()
