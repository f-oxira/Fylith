import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.category_refresh import dump
from core.category_refresh_service import CategoryRefresh
from core.database import Database, now_iso
import cogs.tickets  # Load command annotations before discord channel test doubles are patched.


class Category:
    def __init__(self,guild,overwrites):
        self.id=50;self.guild=guild;self.overwrites=overwrites


class Channel:
    def __init__(self,guild,overwrites):
        self.id=60;self.guild=guild;self.category_id=50;self.overwrites=overwrites
        self.edit=AsyncMock(side_effect=self._edit);self.public=False;self.bot_can_manage=True
    def permissions_for(self,member):
        return SimpleNamespace(view_channel=self.public if member.id==1 else True,manage_channels=self.bot_can_manage)
    async def _edit(self,overwrites,**kwargs):self.overwrites=overwrites


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.guild=SimpleNamespace(id=1,me=SimpleNamespace(id=9),default_role=SimpleNamespace(id=1))
        self.old={'r:1':[0,1024],'r:2':[1024,0]};self.new={'r:1':[0,1024],'r:2':[3072,0]}
        self.category=Category(self.guild,self.new.copy())
        self.channel=Channel(self.guild,{**self.old,'m:10':[3072,0],'m:9':[3072,0]})
        async def fetch(ident):return {50:self.category,60:self.channel}[ident]
        self.guild.fetch_channel=AsyncMock(side_effect=fetch)
        self.cog=SimpleNamespace(_close_locks={})
        self.bot=SimpleNamespace(db=self.db,get_cog=lambda _:self.cog)
        self.svc=CategoryRefresh(self.bot)
        self.tid=await self.db.create_managed_ticket('1','60','general','10','50','help',self.old)
        self.patches=[patch('core.category_refresh_service.discord.CategoryChannel',Category),
                      patch('core.category_refresh_service.discord.TextChannel',Channel),
                      patch('core.category_refresh_service.snapshot',lambda x:x),
                      patch('core.category_refresh_service.category_ticket_overwrites',lambda g,c:c.overwrites),
                      patch('core.category_refresh_service.decode',lambda g,x:__import__('json').loads(x))]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in self.patches:p.stop()
        await self.db.close();self.tmp.cleanup()
    async def row(self):return await self.db.fetchone('SELECT * FROM ticket_category_refresh WHERE ticket_id=?',(self.tid,))
    async def test_refresh_preserves_opener_bot_and_manual_permission(self):
        self.channel.overwrites['r:2']=[0,1024]
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
        self.assertEqual(self.channel.overwrites['r:2'],[2048,1024])
        self.assertEqual(self.channel.overwrites['m:10'],[3072,0])
        self.assertEqual(self.channel.overwrites['m:9'],[3072,0])
        self.assertEqual((await self.row())['baseline'],dump(self.new))
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'unchanged')
    async def test_claimed_sensitive_closed_and_recreated_are_deferred(self):
        for assignment in ("staff_id='11'", "claim_by='11'", "claim_snapshot='{}'", "status='closed'"):
            await self.db.execute("UPDATE tickets SET status='open',ticket_type='general',reopened_manager_only=0,staff_id=NULL,claim_by=NULL,claim_snapshot=NULL WHERE id=?",(self.tid,))
            await self.db.execute(f'UPDATE tickets SET {assignment} WHERE id=?',(self.tid,))
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'deferred')
        self.channel.edit.assert_not_awaited()
    async def test_serializes_with_claim_and_observes_latest_ticket_state(self):
        lock=self.cog._close_locks.setdefault(60,asyncio.Lock())
        await lock.acquire()
        task=asyncio.create_task(self.svc.refresh_ticket(self.guild,self.tid))
        await asyncio.sleep(0)
        await self.db.execute("UPDATE tickets SET staff_id='11' WHERE id=?",(self.tid,))
        lock.release()
        self.assertEqual(await task,'deferred')
        self.channel.edit.assert_not_awaited()
    async def test_emergency_during_refresh_pauses_before_edit(self):
        self.bot.runtime=SimpleNamespace(emergency=True)
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.assertIn('Emergency',(await self.row())['last_error'])
        self.channel.edit.assert_not_awaited()
    async def test_after_edit_mismatch_pauses_without_advancing_baseline(self):
        async def altered(overwrites,**kwargs):self.channel.overwrites={'m:10':[1,0]}
        self.channel.edit.side_effect=altered
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        r=await self.row();self.assertEqual(r['baseline'],dump(self.old));self.assertTrue(r['pending_after'])
    async def test_public_ticket_is_paused_and_bot_access_failure_is_deferred(self):
        self.channel.public=True
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.assertIn('visible to everyone',(await self.row())['last_error'])
        await self.db.execute("UPDATE ticket_category_refresh SET state='ready' WHERE ticket_id=?",(self.tid,))
        self.channel.public=False;self.channel.bot_can_manage=False
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'unavailable')
        self.channel.edit.assert_not_awaited()
    async def test_external_channel_move_pauses(self):
        self.channel.category_id=51
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.assertEqual((await self.row())['state'],'paused')
        self.channel.edit.assert_not_awaited()
    async def test_changed_channel_before_write_pauses_with_intent(self):
        calls=0
        async def fetch(ident):
            nonlocal calls
            if ident==60:
                calls+=1
                if calls==2:self.channel.overwrites={'m:10':[1,0]}
                return self.channel
            return self.category
        self.guild.fetch_channel.side_effect=fetch
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.assertTrue((await self.row())['pending_after'])
        self.channel.edit.assert_not_awaited()
    async def test_api_ambiguous_edit_pauses_and_never_retries(self):
        async def fail(overwrites,**kw):
            self.channel.overwrites=overwrites
            raise RuntimeError('lost response')
        self.channel.edit.side_effect=fail
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        r=await self.row();self.assertEqual(r['state'],'paused');self.assertTrue(r['pending_before']);self.assertTrue(r['pending_after'])
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'not-ready')
        self.channel.edit.assert_awaited_once()
    async def test_interrupted_intent_is_paused_on_restart(self):
        await self.db.execute("UPDATE ticket_category_refresh SET state='applying',pending_before='{}' WHERE ticket_id=?",(self.tid,))
        await self.svc.pause_interrupted()
        self.assertEqual((await self.row())['state'],'paused')
        self.assertEqual((await self.row())['pending_before'],'{}')
    async def test_cancelled_inflight_is_not_blindly_replayed(self):
        self.channel.edit.side_effect=asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):await self.svc.refresh_ticket(self.guild,self.tid)
        self.assertEqual((await self.row())['state'],'applying')
        await self.svc.pause_interrupted()
        self.assertEqual((await self.row())['state'],'paused')
    async def configure_winner(self):
        import discord
        from types import SimpleNamespace as NS
        self.guild.chunked=True;self.guild.owner_id=99
        self.guild.default_role.permissions=discord.Permissions.none()
        low=NS(id=2,permissions=discord.Permissions.none());high=NS(id=3,permissions=discord.Permissions.none())
        self.guild.roles=[self.guild.default_role,low,high];self.guild.me.roles=[]
        self.guild.members=[NS(id=10,roles=[]),NS(id=20,roles=[low]),NS(id=11,roles=[low]),self.guild.me]
        self.channel.overwrites['r:2']=[1024,2048];self.channel.overwrites['m:20']=[3072,0]
        self.new['r:2']=[3072|32768,0];self.category.overwrites['r:2']=self.new['r:2'][:]
        await self.db.execute("UPDATE tickets SET ticket_type='winner',staff_id='20',claim_by='20',claim_snapshot='{}' WHERE id=?",(self.tid,))
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        await self.db.reserve_winner_job(gid,'10')
        await self.db.execute("UPDATE winner_ticket_jobs SET state='created',channel_id='60' WHERE giveaway_id=? AND winner_id='10'",(gid,))
        return {'roles':{'high_staff_role_ids':['3'],'staff_team_role_ids':['2'],'manager_role_ids':[]}},high
    async def test_winner_refresh_keeps_host_and_low_staff_readonly(self):
        cfg,high=await self.configure_winner()
        self.category.overwrites['m:20']=[0,3072]  # host override must win
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('core.checks.winner_high_roles',return_value=[high]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
        self.assertEqual(self.channel.overwrites['m:20'],[3072,0]);self.assertTrue(self.channel.overwrites['r:2'][1]&2048)
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(ticket['staff_id'],'20');self.assertEqual(ticket['claim_snapshot'],'{}')
    async def test_winner_refresh_pauses_if_it_would_allow_low_staff_write(self):
        cfg,high=await self.configure_winner()
        self.category.overwrites['m:11']=[3072,0]
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('core.checks.winner_high_roles',return_value=[high]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.channel.edit.assert_not_awaited()
    async def test_winner_review_requires_strict_current_privacy(self):
        cfg,high=await self.configure_winner()
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused' WHERE ticket_id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('core.checks.winner_high_roles',return_value=[high]):
            self.channel.overwrites['m:11']=[3072,0]
            self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'mismatch')
            self.channel.overwrites.pop('m:11')
            self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'adopted')
        self.channel.edit.assert_not_awaited()
    async def test_winner_test_uses_test_metadata_not_real_giveaway(self):
        cfg,high=await self.configure_winner()
        await self.db.execute("DELETE FROM winner_ticket_jobs WHERE channel_id='60'")
        await self.db.execute("UPDATE tickets SET is_test=1,staff_id=NULL,claim_by=NULL,claim_snapshot=NULL WHERE id=?",(self.tid,))
        await self.db.execute("INSERT INTO test_ticket_metadata(ticket_id,channel_id,host_id) VALUES(?,'60','10')",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('core.checks.winner_high_roles',return_value=[high]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
        self.assertEqual(self.channel.overwrites['m:10'],[3072,0])
    async def test_winner_refresh_requires_verified_host_mapping(self):
        cfg,high=await self.configure_winner()
        await self.db.execute("UPDATE winner_ticket_jobs SET state='creating' WHERE channel_id='60'")
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('core.checks.winner_high_roles',return_value=[high]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'deferred')
        self.channel.edit.assert_not_awaited()
    async def test_manager_only_recreation_never_grants_opener_or_nonmanager_access(self):
        manager=self.configure_report_guild()
        self.channel.overwrites.pop('m:10')
        self.category.overwrites['m:10']=[1024,0]
        await self.db.execute("UPDATE tickets SET ticket_type='winner',reopened_manager_only=1 WHERE id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value={})),patch('cogs.tickets.sensitive_manager_roles',return_value=[manager]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
            self.assertNotIn('m:10',self.channel.overwrites)
            self.category.overwrites['r:3']=[1024,0]
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.assertNotIn('r:3',self.channel.overwrites)
        self.channel.edit.assert_awaited_once()
    async def test_manager_only_recovery_adopt_refuses_opener_visibility(self):
        manager=self.configure_report_guild();self.channel.overwrites.pop('m:10')
        await self.db.execute("UPDATE tickets SET ticket_type='winner',reopened_manager_only=1 WHERE id=?",(self.tid,))
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused' WHERE ticket_id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value={})),patch('cogs.tickets.sensitive_manager_roles',return_value=[manager]):
            self.channel.overwrites['m:10']=[1024,0]
            self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'mismatch')
            self.channel.overwrites.pop('m:10')
            self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'adopted')
        self.channel.edit.assert_not_awaited()
    async def test_manager_only_claim_preserves_snapshotless_claim(self):
        manager=self.configure_report_guild();self.channel.overwrites.pop('m:10')
        await self.db.execute("UPDATE tickets SET reopened_manager_only=1,staff_id='20',claim_by='20' WHERE id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value={})),patch('cogs.tickets.sensitive_manager_roles',return_value=[manager]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
        row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(row['staff_id'],'20');self.assertIsNone(row['claim_snapshot'])
    def configure_report_guild(self):
        from types import SimpleNamespace as NS
        import discord
        self.guild.chunked=True;self.guild.owner_id=99
        self.guild.default_role.permissions=discord.Permissions.none()
        manager=NS(id=2,permissions=discord.Permissions.none())
        staff=NS(id=3,permissions=discord.Permissions.none())
        opener=NS(id=10,roles=[staff]);self.guild.me.roles=[]
        outsider=NS(id=11,roles=[staff])
        self.guild.roles=[self.guild.default_role,manager,staff]
        self.guild.members=[opener,self.guild.me,outsider]
        return manager
    async def test_report_refresh_only_when_current_and_proposed_maps_are_private(self):
        manager=self.configure_report_guild()
        await self.db.execute("UPDATE tickets SET ticket_type='staff_report' WHERE id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value={})),patch('cogs.tickets.sensitive_manager_roles',return_value=[manager]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
        self.assertEqual((await self.row())['baseline'],dump(self.new))
        self.channel.edit.assert_awaited_once()
    async def test_report_refresh_rejects_new_nonmanager_visibility(self):
        manager=self.configure_report_guild()
        self.category.overwrites['r:3']=[1024,0]
        await self.db.execute("UPDATE tickets SET ticket_type='staff_report' WHERE id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value={})),patch('cogs.tickets.sensitive_manager_roles',return_value=[manager]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        self.assertIn('privacy',(await self.row())['last_error'])
        self.channel.edit.assert_not_awaited()
    async def test_report_refresh_fails_closed_for_unverified_member_cache(self):
        self.configure_report_guild();self.guild.chunked=False;self.guild.chunk=AsyncMock()
        await self.db.execute("UPDATE tickets SET ticket_type='staff_report' WHERE id=?",(self.tid,))
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'unavailable')
        self.channel.edit.assert_not_awaited()
    async def test_report_review_requires_verified_private_channel(self):
        manager=self.configure_report_guild()
        await self.db.execute("UPDATE tickets SET ticket_type='staff_report' WHERE id=?",(self.tid,))
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused' WHERE ticket_id=?",(self.tid,))
        with patch('core.config_store.load_config',AsyncMock(return_value={})),patch('cogs.tickets.sensitive_manager_roles',return_value=[manager]):
            self.channel.overwrites['m:11']=[1024,0]
            self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'mismatch')
            self.channel.overwrites.pop('m:11')
            self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'adopted')
        self.channel.edit.assert_not_awaited()
    async def configure_claimed(self):
        import json,discord
        from types import SimpleNamespace as NS
        self.guild.chunked=True;self.guild.owner_id=99
        self.guild.default_role.permissions=discord.Permissions.none()
        staff=NS(id=2,permissions=discord.Permissions.none())
        self.guild.roles=[self.guild.default_role,staff]
        self.guild.me.roles=[]
        self.guild.members=[NS(id=10,roles=[staff]),NS(id=20,roles=[staff]),NS(id=12,roles=[staff]),self.guild.me]
        self.new['r:2']=[3072|32768,0]
        self.category.overwrites['r:2']=self.new['r:2'][:]
        self.channel.overwrites['r:2']=[1024,2048]
        self.channel.overwrites['m:12']=[0,2048]
        self.channel.overwrites['m:20']=[3072,0]
        before={'2':{'view_channel':True,'send_messages':None,'read_message_history':None,'changed_history':False},
                '12':{'view_channel':None,'send_messages':None,'read_message_history':None,'changed_history':False},
                '20':{'view_channel':None,'send_messages':None,'read_message_history':None,'changed_history':True}}
        await self.db.execute("UPDATE tickets SET staff_id='20',claim_by='20',claim_snapshot=? WHERE id=?",(json.dumps(before),self.tid))
        return {'roles':{'staff_team_role_ids':['2'],'high_staff_role_ids':[],'manager_role_ids':[],
                         'ticket_manager_role_ids':[],'ticket_close_role_ids':[]}}
    async def test_claimed_refresh_commits_channel_and_claim_baseline_atomically(self):
        import json
        cfg=await self.configure_claimed()
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'updated')
        self.assertTrue(self.channel.overwrites['r:2'][1]&2048)
        self.assertTrue(self.channel.overwrites['m:12'][1]&2048)
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.assertTrue(json.loads(ticket['claim_snapshot'])['2']['send_messages'])
        row=await self.row();self.assertEqual(row['state'],'ready');self.assertEqual(row['baseline'],dump(self.new));self.assertIsNone(row['pending_claim_before'])
    async def test_claimed_refresh_defers_when_new_staff_not_in_snapshot(self):
        cfg=await self.configure_claimed()
        self.guild.members.append(SimpleNamespace(id=13,roles=[self.guild.roles[1]]))
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'deferred')
        self.channel.edit.assert_not_awaited()
    async def test_claimed_refresh_lost_response_retains_both_snapshots(self):
        cfg=await self.configure_claimed()
        async def fail(overwrites,**kw):
            self.channel.overwrites=overwrites
            raise RuntimeError('lost response')
        self.channel.edit.side_effect=fail
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        row=await self.row();self.assertEqual(row['state'],'paused');self.assertEqual(row['pending_staff_id'],'20')
        self.assertTrue(row['pending_claim_before']);self.assertTrue(row['pending_claim_snapshot'])
        ticket=await self.db.fetchone('SELECT claim_snapshot FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(ticket['claim_snapshot'],row['pending_claim_before'])
    async def test_claimed_refresh_transaction_failure_keeps_prior_snapshot(self):
        cfg=await self.configure_claimed()
        await self.db.execute("CREATE TRIGGER fail_refresh_claim BEFORE UPDATE OF claim_snapshot ON tickets BEGIN SELECT RAISE(ABORT,'injected'); END")
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        row=await self.row();ticket=await self.db.fetchone('SELECT claim_snapshot FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(row['baseline'],dump(self.old));self.assertEqual(ticket['claim_snapshot'],row['pending_claim_before'])
        self.assertEqual(row['state'],'paused')
    async def create_uncertain_claim(self,*,applied):
        cfg=await self.configure_claimed()
        async def fail(overwrites,**kw):
            if applied:self.channel.overwrites=overwrites
            raise RuntimeError('response lost')
        self.channel.edit.side_effect=fail
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        return cfg
    async def test_claim_recovery_after_acceptance_commits_correct_snapshot_and_audit(self):
        import json
        cfg=await self.create_uncertain_claim(applied=True)
        before=await self.row()
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.resolve_claim_after_review(self.guild,self.tid,123),'applied')
        row=await self.row();ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(row['state'],'ready');self.assertEqual(row['baseline'],dump(self.new))
        self.assertTrue(json.loads(ticket['claim_snapshot'])['2']['send_messages'])
        audit=await self.db.fetchone('SELECT * FROM ticket_category_refresh_audit WHERE ticket_id=?',(self.tid,))
        self.assertEqual(audit['action'],'claim-confirmed-after');self.assertEqual(audit['pending_claim_before'],before['pending_claim_before'])
        self.assertEqual(audit['pending_claim_after'],before['pending_claim_snapshot'])
        self.channel.edit.assert_awaited_once()
    async def test_claim_recovery_before_acceptance_retains_old_baselines(self):
        cfg=await self.create_uncertain_claim(applied=False)
        before=await self.row()
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.resolve_claim_after_review(self.guild,self.tid,123),'not-applied')
        row=await self.row();ticket=await self.db.fetchone('SELECT claim_snapshot FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(row['baseline'],dump(self.old));self.assertEqual(ticket['claim_snapshot'],before['pending_claim_before'])
        self.channel.edit.assert_awaited_once()
    async def test_claim_recovery_rejects_changed_permissions_or_staff_inventory(self):
        cfg=await self.create_uncertain_claim(applied=True)
        self.channel.overwrites['m:88']=[1024,0]
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            self.assertEqual(await self.svc.resolve_claim_after_review(self.guild,self.tid,123),'mismatch')
            self.channel.overwrites.pop('m:88')
            self.guild.members.append(SimpleNamespace(id=13,roles=[self.guild.roles[1]]))
            self.assertIn(await self.svc.resolve_claim_after_review(self.guild,self.tid,123),('unavailable','unsupported'))
        self.assertEqual((await self.row())['state'],'paused')
    async def test_claim_recovery_audit_failure_rolls_back_both_updates(self):
        cfg=await self.create_uncertain_claim(applied=True)
        before=await self.row()
        await self.db.execute("CREATE TRIGGER fail_claim_recovery BEFORE INSERT ON ticket_category_refresh_audit BEGIN SELECT RAISE(ABORT,'injected'); END")
        with patch('core.config_store.load_config',AsyncMock(return_value=cfg)),patch('cogs.tickets.manager_plus_roles',return_value=[]):
            with self.assertRaises(Exception):await self.svc.resolve_claim_after_review(self.guild,self.tid,123)
        row=await self.row();ticket=await self.db.fetchone('SELECT claim_snapshot FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(row['state'],'paused');self.assertEqual(row['baseline'],dump(self.old));self.assertEqual(ticket['claim_snapshot'],before['pending_claim_before'])
    async def test_review_adopts_without_changing_discord_and_preserves_evidence(self):
        async def fail(overwrites,**kw):
            self.channel.overwrites=overwrites
            raise RuntimeError('lost response')
        self.channel.edit.side_effect=fail
        self.assertEqual(await self.svc.refresh_ticket(self.guild,self.tid),'paused')
        before=dict(await self.row())
        self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'adopted')
        row=await self.row();self.assertEqual(row['state'],'ready');self.assertEqual(row['baseline'],dump(self.new));self.assertIsNone(row['pending_after'])
        audit=await self.db.fetchone('SELECT * FROM ticket_category_refresh_audit WHERE ticket_id=?',(self.tid,))
        self.assertEqual(audit['actor_id'],'123');self.assertEqual(audit['pending_before'],before['pending_before']);self.assertEqual(audit['pending_after'],before['pending_after'])
        self.channel.edit.assert_awaited_once()
    async def test_review_rejects_unsafe_or_claimed_and_never_edits(self):
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused',pending_before='{}' WHERE ticket_id=?",(self.tid,))
        self.channel.public=True
        self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'mismatch')
        self.channel.public=False
        await self.db.execute("UPDATE tickets SET staff_id='11' WHERE id=?",(self.tid,))
        self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'unsupported')
        self.assertEqual((await self.row())['state'],'paused')
        self.assertEqual(await self.db.fetchall('SELECT * FROM ticket_category_refresh_audit'),[])
        self.channel.edit.assert_not_awaited()
    async def test_review_audit_failure_rolls_back_baseline(self):
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused',pending_before='{}' WHERE ticket_id=?",(self.tid,))
        await self.db.execute("CREATE TRIGGER fail_refresh_audit BEFORE INSERT ON ticket_category_refresh_audit BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.svc.adopt_after_review(self.guild,self.tid,123)
        row=await self.row();self.assertEqual(row['state'],'paused');self.assertEqual(row['baseline'],dump(self.old));self.assertEqual(row['pending_before'],'{}')
    async def test_review_detects_concurrent_discord_change(self):
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused' WHERE ticket_id=?",(self.tid,))
        calls=0
        async def fetch(ident):
            nonlocal calls
            if ident==60:
                calls+=1
                if calls==2:self.channel.overwrites={'m:10':[1,0]}
                return self.channel
            return self.category
        self.guild.fetch_channel.side_effect=fetch
        self.assertEqual(await self.svc.adopt_after_review(self.guild,self.tid,123),'changed')
        self.assertEqual((await self.row())['state'],'paused')
    async def test_unenrolled_ticket_never_mutated(self):
        tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,category_id,subject,status,created_at) VALUES('1','61','general','10','50','old','open',?)",(now_iso(),))
        self.assertEqual(await self.svc.refresh_ticket(self.guild,tid),'not-enrolled')
        self.channel.edit.assert_not_awaited()
    async def test_winner_registration_does_not_enroll_existing_ticket(self):
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        gw=dict(await self.db.get_giveaway_by_id(gid))
        await self.db.reserve_winner_job(gid,'10')
        await self.db.execute('UPDATE winner_ticket_jobs SET category_snapshot=?,category_snapshot_category_id=? WHERE giveaway_id=? AND winner_id=?',(dump(self.old),'50',gid,'10'))
        await self.db.execute('DELETE FROM ticket_category_refresh WHERE ticket_id=?',(self.tid,))
        await self.db.register_winner_channel(gw,'10','60','50')
        self.assertIsNone(await self.row())
    async def test_new_winner_registration_uses_job_baseline_atomically(self):
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','gift','20',60,1,?)",(now_iso(),))
        gw=dict(await self.db.get_giveaway_by_id(gid))
        await self.db.reserve_winner_job(gid,'11')
        await self.db.execute('UPDATE winner_ticket_jobs SET category_snapshot=?,category_snapshot_category_id=? WHERE giveaway_id=? AND winner_id=?',(dump(self.old),'50',gid,'11'))
        await self.db.register_winner_channel(gw,'11','70','50')
        row=await self.db.fetchone('SELECT r.baseline,t.ticket_type FROM ticket_category_refresh r JOIN tickets t ON r.ticket_id=t.id WHERE t.channel_id=?',('70',))
        self.assertEqual(row['baseline'],dump(self.old));self.assertEqual(row['ticket_type'],'winner')
    async def test_recreation_reuses_only_a_durable_precreate_baseline_for_previously_managed_ticket(self):
        await self.db.execute("UPDATE tickets SET status='closed' WHERE id=?",(self.tid,))
        await self.db.execute("INSERT INTO ticket_recreate_jobs(ticket_id,guild_id,previous_channel_id,state,marker,updated_at,category_snapshot,category_snapshot_category_id) VALUES(?,'1','60','creating','stable','now',?,'50')",(self.tid,dump(self.old)))
        # Caller passing a newer category cannot replace the stored baseline.
        await self.db.finish_ticket_recreation('1',self.tid,'60','62','50','20',self.new)
        row=await self.row();self.assertEqual(row['channel_id'],'62');self.assertEqual(row['baseline'],dump(self.old))
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertEqual(ticket['reopened_manager_only'],1)
    async def test_recreation_does_not_enroll_legacy_ticket_even_with_job_snapshot(self):
        await self.db.execute('DELETE FROM ticket_category_refresh WHERE ticket_id=?',(self.tid,))
        await self.db.execute("UPDATE tickets SET status='closed' WHERE id=?",(self.tid,))
        await self.db.execute("INSERT INTO ticket_recreate_jobs(ticket_id,guild_id,previous_channel_id,state,marker,updated_at,category_snapshot,category_snapshot_category_id) VALUES(?,'1','60','creating','stable','now',?,'50')",(self.tid,dump(self.old)))
        await self.db.finish_ticket_recreation('1',self.tid,'60','62','50','20')
        self.assertIsNone(await self.row())
    async def test_recreation_does_not_adopt_baseline_for_different_category(self):
        await self.db.execute("UPDATE tickets SET status='closed' WHERE id=?",(self.tid,))
        await self.db.execute("INSERT INTO ticket_recreate_jobs(ticket_id,guild_id,previous_channel_id,state,marker,updated_at,category_snapshot,category_snapshot_category_id) VALUES(?,'1','60','creating','stable','now',?,'51')",(self.tid,dump(self.old)))
        await self.db.finish_ticket_recreation('1',self.tid,'60','62','50','20')
        self.assertIsNone(await self.row())
    async def test_recreation_removes_registry_even_if_caller_passes_baseline(self):
        await self.db.execute("UPDATE tickets SET status='closed' WHERE id=?",(self.tid,))
        await self.db.finish_ticket_recreation('1',self.tid,'60','62','50','20',self.new)
        self.assertIsNone(await self.row())
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.assertEqual(ticket['reopened_manager_only'],1)
