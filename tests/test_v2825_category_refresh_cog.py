import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from core.database import Database,now_iso
from cogs.category_refresh import CategoryRefreshCog,CategoryRefreshGroup


class Category:
    def __init__(self,overwrites,ident=50):
        self.overwrites=overwrites;self.id=ident;self.guild=SimpleNamespace(id=1)


class RefreshCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.guild=SimpleNamespace(id=1)
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda ident:self.guild if ident==1 else None)
        self.cog=CategoryRefreshCog(self.bot)
        await self.db.execute("INSERT INTO ticket_category_refresh_settings(guild_id,enabled,updated_at,updated_by) VALUES('1',1,0,'44')")
        self.tid=await self.db.create_managed_ticket('1','60','general','10','50','help',{'r:1':[0,1]})
        self.other=await self.db.create_managed_ticket('1','61','general','11','50','help',{'r:1':[0,1]})
        await self.db.execute("UPDATE tickets SET staff_id='55' WHERE id=?",(self.other,))
        await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,category_id,subject,status,created_at) VALUES('1','62','general','12','50','old','open',?)",(now_iso(),))
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_reconcile_only_ready_registered_unclaimed_tickets(self):
        self.cog.service.refresh_ticket=AsyncMock(return_value='updated')
        with patch('cogs.category_refresh.asyncio.sleep',AsyncMock()):await self.cog.reconcile()
        self.cog.service.refresh_ticket.assert_awaited_once_with(self.guild,self.tid)
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused' WHERE ticket_id=?",(self.tid,))
        self.cog.service.refresh_ticket.reset_mock()
        with patch('cogs.category_refresh.asyncio.sleep',AsyncMock()):await self.cog.reconcile()
        self.cog.service.refresh_ticket.assert_not_awaited()
    async def test_default_disabled_never_refreshes_or_wakes(self):
        await self.db.execute("DELETE FROM ticket_category_refresh_settings WHERE guild_id='1'")
        self.cog.service.refresh_ticket=AsyncMock()
        with patch('cogs.category_refresh.asyncio.sleep',AsyncMock()):await self.cog.reconcile()
        self.cog.service.refresh_ticket.assert_not_awaited()
        with patch('cogs.category_refresh.discord.CategoryChannel',Category),patch('cogs.category_refresh.snapshot',lambda x:x):
            await self.cog.on_guild_channel_update(Category({'r:1':[1,0]}),Category({'r:1':[0,1]}))
        self.assertFalse(self.cog.wake.is_set())

    async def test_enable_requires_explicit_confirmation_and_audits(self):
        self.bot.get_cog=lambda _:self.cog
        group=CategoryRefreshGroup(self.bot);i=self.interaction()
        await self.db.execute("DELETE FROM ticket_category_refresh_settings WHERE guild_id='1'")
        with patch('cogs.category_refresh.is_manager',AsyncMock(return_value=True)):
            await group.configure.callback(group,i,True,False)
            self.assertIsNone(await self.db.fetchone("SELECT * FROM ticket_category_refresh_settings WHERE guild_id='1'"))
            await group.configure.callback(group,i,True,True)
        self.assertEqual((await self.db.fetchone('SELECT enabled FROM ticket_category_refresh_settings'))['enabled'],1)
        self.assertEqual((await self.db.fetchone('SELECT actor_id FROM ticket_category_refresh_setting_audit'))['actor_id'],'44')
        self.assertTrue(self.cog.wake.is_set())

    async def test_configuration_and_audit_are_atomic(self):
        self.bot.get_cog=lambda _:self.cog
        group=CategoryRefreshGroup(self.bot);i=self.interaction()
        await self.db.execute("CREATE TRIGGER fail_setting_audit BEFORE INSERT ON ticket_category_refresh_setting_audit BEGIN SELECT RAISE(ABORT,'injected'); END")
        with patch('cogs.category_refresh.is_manager',AsyncMock(return_value=True)):
            with self.assertRaises(Exception):await group.configure.callback(group,i,False,False)
        self.assertEqual((await self.db.fetchone('SELECT enabled FROM ticket_category_refresh_settings'))['enabled'],1)
        self.assertEqual(await self.db.fetchall('SELECT * FROM ticket_category_refresh_setting_audit'),[])

    async def test_disabling_waits_for_inflight_and_stops_stale_scans(self):
        import asyncio
        self.bot.get_cog=lambda _:self.cog
        started=asyncio.Event();release=asyncio.Event()
        async def refresh(*args):started.set();await release.wait()
        self.cog.service.refresh_ticket=AsyncMock(side_effect=refresh)
        group=CategoryRefreshGroup(self.bot);i=self.interaction();real_sleep=asyncio.sleep
        with patch('cogs.category_refresh.is_manager',AsyncMock(return_value=True)),patch('cogs.category_refresh.asyncio.sleep',AsyncMock()):
            task=asyncio.create_task(self.cog.reconcile());await started.wait()
            disable=asyncio.create_task(group.configure.callback(group,i,False,False))
            await real_sleep(0)
            self.assertFalse(disable.done());release.set()
            await asyncio.gather(task,disable)
            await self.cog.reconcile()
        self.cog.service.refresh_ticket.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT enabled FROM ticket_category_refresh_settings'))['enabled'],0)

    async def test_emergency_mode_stops_new_refreshes(self):
        self.bot.runtime=SimpleNamespace(emergency=True)
        self.cog.service.refresh_ticket=AsyncMock()
        await self.cog.reconcile()
        self.cog.service.refresh_ticket.assert_not_awaited()
    async def test_failure_on_one_ticket_does_not_block_another(self):
        await self.db.execute("UPDATE tickets SET staff_id=NULL WHERE id=?",(self.other,))
        self.cog.service.refresh_ticket=AsyncMock(side_effect=[RuntimeError('error'),'updated'])
        with patch('cogs.category_refresh.asyncio.sleep',AsyncMock()):await self.cog.reconcile()
        self.assertEqual(self.cog.service.refresh_ticket.await_count,2)
    async def test_category_events_wake_worker_only_for_changed_overwrites(self):
        with patch('cogs.category_refresh.discord.CategoryChannel',Category),patch('cogs.category_refresh.snapshot',lambda x:x):
            await self.cog.on_guild_channel_update(Category({'r:1':[1,0]}),Category({'r:1':[1,0]}))
            self.assertFalse(self.cog.wake.is_set())
            await self.cog.on_guild_channel_update(Category({'r:1':[1,0]}),Category({'r:1':[0,1]},ident=999))
            self.assertFalse(self.cog.wake.is_set())
            await self.cog.on_guild_channel_update(Category({'r:1':[1,0]}),Category({'r:1':[0,1]}))
            self.assertTrue(self.cog.wake.is_set())
    def interaction(self):
        return SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=44),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def test_status_authorized_attaches_evidence_privately(self):
        await self.db.execute("UPDATE ticket_category_refresh SET state='paused',pending_before='{}',last_error='inspect' WHERE ticket_id=?",(self.tid,))
        group=CategoryRefreshGroup(self.bot);i=self.interaction()
        with patch('cogs.category_refresh.is_manager',AsyncMock(return_value=True)):
            await group.status.callback(group,i,self.tid)
        kwargs=i.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        evidence=json.loads(kwargs['file'].fp.getvalue())
        self.assertEqual(evidence['state'],'paused');self.assertEqual(evidence['pending_before'],'{}')
    async def test_status_and_adopt_deny_nonmanagers_before_database_or_service(self):
        group=CategoryRefreshGroup(self.bot);i=self.interaction()
        with patch('cogs.category_refresh.is_manager',AsyncMock(return_value=False)):
            await group.status.callback(group,i,self.tid)
            await group.adopt.callback(group,i,self.tid,True)
        self.assertEqual(i.response.send_message.await_count,2)
        i.response.defer.assert_not_awaited()
    async def test_adopt_requires_confirmation_and_invokes_service(self):
        self.bot.get_cog=lambda _:self.cog
        self.cog.service.adopt_after_review=AsyncMock(return_value='adopted')
        group=CategoryRefreshGroup(self.bot);i=self.interaction()
        with patch('cogs.category_refresh.is_manager',AsyncMock(return_value=True)):
            await group.adopt.callback(group,i,self.tid,False)
            self.cog.service.adopt_after_review.assert_not_awaited()
            await group.adopt.callback(group,i,self.tid,True)
        self.cog.service.adopt_after_review.assert_awaited_once_with(self.guild,self.tid,44)
        self.assertIn('not changed',i.followup.send.await_args.args[0])
