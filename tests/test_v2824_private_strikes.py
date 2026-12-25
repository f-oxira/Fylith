import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from core.database import Database, now_epoch
from cogs.private_strikes import PrivateStrikeService, PrivateStrikeGroup, safe_review_channel


class PrivateStrikesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Database(str(Path(self.tmp.name)/'db'))
        await self.db.init()
        self.guild=SimpleNamespace(id=1)
        self.channel=SimpleNamespace(id=9,send=AsyncMock(return_value=SimpleNamespace(id=42)))
        self.guild.get_channel=lambda n:self.channel if n==9 else None
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda _:self.guild,user=SimpleNamespace(id=99))
        self.service=PrivateStrikeService(self.bot)
        self.bot.get_cog=lambda _:self.service
        self.group=PrivateStrikeGroup(self.bot)
        self.now=now_epoch()
        await self.db.execute("INSERT INTO strike_settings(guild_id,auto_expiry) VALUES('1',1)")
        self.strike=await self.db.execute("INSERT INTO staff_strikes(guild_id,user_id,issuer_id,amount,remaining,reason,issued_at,expires_at,state) VALUES('1','10','20',1,1,'sensitive original',?,?,'active')",(self.now,self.now+3600))
        await self.db.execute("INSERT INTO private_strike_settings(guild_id,channel_id,reminder_seconds) VALUES('1','9',7200)")
        self.settings=await self.db.fetchone("SELECT * FROM private_strike_settings WHERE guild_id='1'")
        self.patches=[patch('cogs.private_strikes.safe_review_channel',AsyncMock(return_value=True)),patch('cogs.private_strikes.load_config',AsyncMock(return_value={}))]
        for p in self.patches:p.start()

    async def asyncTearDown(self):
        for p in reversed(self.patches):p.stop()
        await self.db.close();self.tmp.cleanup()

    async def test_effective_nonmanager_access_is_rejected(self):
        default=SimpleNamespace(id=1,position=0,permissions=SimpleNamespace(administrator=False))
        staff=SimpleNamespace(id=10,position=9,permissions=SimpleNamespace(administrator=False))
        mgr=SimpleNamespace(id=20,position=5,permissions=SimpleNamespace(administrator=False))
        me=SimpleNamespace(id=99,guild_permissions=SimpleNamespace(administrator=False),roles=[])
        other=SimpleNamespace(id=8,guild_permissions=SimpleNamespace(administrator=False),roles=[staff])
        guild=SimpleNamespace(id=1,owner_id=2,default_role=default,me=me,chunked=True,roles=[default,staff,mgr],members=[me,other],get_role=lambda n:{1:default,10:staff,20:mgr}.get(n))
        channel=SimpleNamespace(guild=guild)
        cfg={'roles':{'staff_team_role_ids':['10'],'high_staff_role_ids':[],'manager_role_ids':['20']}}
        def permissions(subject):
            visible=subject.id in (99,20,8)
            return SimpleNamespace(view_channel=visible,send_messages=True,embed_links=True)
        channel.permissions_for=permissions
        with patch('cogs.private_strikes.discord.TextChannel',SimpleNamespace):
            self.assertFalse(await safe_review_channel(guild,channel,cfg))
            channel.permissions_for=lambda subject:SimpleNamespace(view_channel=subject.id in (99,20),send_messages=True,embed_links=True)
            self.assertTrue(await safe_review_channel(guild,channel,cfg))

    async def test_reminders_are_opt_in_and_do_not_include_reason_or_ping(self):
        off=dict(self.settings);off['reminder_seconds']=0
        await self.service.queue_due(off)
        self.assertEqual(await self.db.fetchall('SELECT * FROM private_strike_delivery'),[])
        await self.service.queue_due(self.settings);await self.service.queue_due(self.settings)
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM private_strike_delivery')),1)
        await self.service.flush('1');await self.service.flush('1')
        self.channel.send.assert_awaited_once()
        kwargs=self.channel.send.await_args.kwargs
        self.assertNotIn('sensitive original',str(kwargs['embed'].to_dict()))
        self.assertFalse(kwargs['allowed_mentions'].users)
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_delivery'))['state'],'sent')

    async def test_unverified_channel_never_receives_private_data(self):
        await self.service.queue_due(self.settings)
        with patch('cogs.private_strikes.safe_review_channel',AsyncMock(return_value=False)):
            await self.service.flush('1')
        self.channel.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_delivery'))['state'],'pending')

    async def test_uncertain_send_never_automatically_retries(self):
        await self.service.queue_due(self.settings)
        self.channel.send.side_effect=RuntimeError('response lost')
        await self.service.flush('1');await self.service.flush('1')
        self.channel.send.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_delivery'))['state'],'uncertain')

    async def test_cancelled_strike_never_gets_queued_reminder(self):
        await self.service.queue_due(self.settings)
        await self.db.execute("UPDATE staff_strikes SET state='removed',remaining=0 WHERE id=?",(self.strike,))
        await self.service.flush('1')
        self.channel.send.assert_not_awaited()
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_delivery'))['state'],'cancelled')

    async def test_appeal_owns_strike_and_never_removes_it(self):
        member=SimpleNamespace(id=10)
        i=SimpleNamespace(guild=self.guild,user=member,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.private_strikes.discord.Member',SimpleNamespace):
            await self.group.get_command('appeal').callback(self.group,i,self.strike,'Please review this')
        self.assertIn('not been removed',i.followup.send.await_args.args[0])
        row=await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?',(self.strike,))
        self.assertEqual((row['state'],row['remaining'],row['reason']),('active',1,'sensitive original'))
        self.assertEqual((await self.db.fetchone('SELECT * FROM private_strike_appeals'))['reason'],'Please review this')
        member.id=11
        i.response.send_message.reset_mock()
        with patch('cogs.private_strikes.discord.Member',SimpleNamespace):
            await self.group.get_command('appeal').callback(self.group,i,self.strike,'not mine')
        self.assertIn('belongs to you',i.response.send_message.await_args.args[0])

    async def test_manager_appeal_queue_is_guild_scoped_and_does_not_show_reasons(self):
        pending=await self.db.execute("INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at) VALUES('1',?,'10','Sensitive appeal reason',?)",(self.strike,self.now))
        await self.db.execute("INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at) VALUES('2',?,'20','Other guild secret',?)",(self.strike,self.now))
        await self.db.execute("INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at,status,reviewed_at) VALUES('1',?,'30','Already decided',?,'accepted',?)",(self.strike,self.now,self.now))
        i=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.private_strikes.is_manager',AsyncMock(return_value=True)):
            await self.group.get_command('queue').callback(self.group,i)
        kwargs=i.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        self.assertFalse(kwargs['allowed_mentions'].users)
        description=kwargs['embed'].description
        self.assertIn(f'Appeal #{pending}',description)
        self.assertIn(f'Strike #{self.strike}',description)
        self.assertIn('staff member `10`',description)
        self.assertNotIn('Sensitive appeal reason',description)
        self.assertNotIn('Other guild secret',description)
        self.assertNotIn('Already decided',description)

    async def test_appeal_queue_denies_non_manager(self):
        i=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.private_strikes.is_manager',AsyncMock(return_value=False)):
            await self.group.get_command('queue').callback(self.group,i)
        self.assertIn('Only Manager+',i.response.send_message.await_args.args[0])
        self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral'])

    async def test_uncertain_recovery_checks_history_before_retry(self):
        await self.service.queue_due(self.settings)
        await self.db.execute("UPDATE private_strike_delivery SET state='uncertain'")
        async def history(**kwargs):
            yield SimpleNamespace(author=SimpleNamespace(id=99),embeds=[SimpleNamespace(footer=SimpleNamespace(text='Private strike delivery #1'))],id=99)
        self.channel.history=history
        with patch('cogs.private_strikes.can_read_history',return_value=True):
            result=await self.service.resolve(self.guild,1,True)
        self.assertIn('recovered',result)
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_delivery'))['state'],'sent')
        self.channel.send.assert_not_awaited()

    async def test_uncertain_delivery_never_resets_without_confirmation(self):
        await self.service.queue_due(self.settings)
        await self.db.execute("UPDATE private_strike_delivery SET state='uncertain'")
        result=await self.service.resolve(self.guild,1,False)
        self.assertIn('confirm_missing',result)
        self.assertEqual((await self.db.fetchone('SELECT state FROM private_strike_delivery'))['state'],'uncertain')

    async def test_manager_notes_preserve_strike_and_are_restricted(self):
        i=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.private_strikes.is_manager',AsyncMock(return_value=False)):
            await self.group.get_command('note').callback(self.group,i,self.strike,'private')
        self.assertEqual(await self.db.fetchall('SELECT * FROM private_strike_notes'),[])
        with patch('cogs.private_strikes.is_manager',AsyncMock(return_value=True)):
            await self.group.get_command('note').callback(self.group,i,self.strike,'private')
        self.assertEqual((await self.db.fetchone('SELECT * FROM private_strike_notes'))['note'],'private')
        self.assertEqual((await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?',(self.strike,)))['reason'],'sensitive original')
