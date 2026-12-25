import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.database import Database, now_iso
from cogs.loa import LOAGroup
from cogs.loa_effects import LOAEffects
from tests.test_loa_effects import FakeMember
from tests.test_loa_decisions import FakeChannel

class LOAEndLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
        self.role=SimpleNamespace(id=50); self.member=FakeMember()
        self.guild=SimpleNamespace(id=1,get_member=lambda uid:self.member,fetch_member=AsyncMock(return_value=self.member),get_role=lambda rid:self.role)
        self.board=FakeChannel(200); self.bot=SimpleNamespace(db=self.db,get_guild=lambda gid:self.guild,runtime=SimpleNamespace(emergency=False))
        self.group=LOAGroup(self.bot); self.group.decision_channel=AsyncMock(return_value=self.board); self.group.notify=AsyncMock(return_value=True)
        self.fx=LOAEffects(self.bot); self.bot.get_cog=lambda name:self.fx if name=='LOAEffects' else None
        self.bot.tree=SimpleNamespace(get_command=lambda name:self.group)
        await self.db.execute('INSERT INTO loa_role_config VALUES(?,?,?)',('1','50','hash'))
        self.today=datetime.datetime.now(datetime.timezone.utc).date()
    async def asyncTearDown(self): await self.db.close(); self.tmp.cleanup()
    async def app(self,start,end):
        return await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',('1','10',start.isoformat(),end.isoformat(),'secret','approved',now_iso(),now_iso()))
    async def runfx(self,day):
        with patch('cogs.loa_effects.loa_role_policy',return_value=False): await self.fx.reconcile(day.isoformat())
    async def test_natural_end_removes_both_then_posts_once_and_never_reapplies(self):
        rid=await self.app(self.today,self.today)
        await self.runfx(self.today)
        self.assertEqual(self.member.nick,'Alex [LOA]'); self.assertIn(self.role,self.member.roles)
        async def send_after_cleanup(**kwargs):
            self.assertIsNone(self.member.nick); self.assertNotIn(self.role,self.member.roles)
            return await self.board._send(**kwargs)
        self.board.send.side_effect=send_after_cleanup
        await self.runfx(self.today+datetime.timedelta(days=1))
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,))
        self.assertEqual((row['status'],row['end_cause']),('ended','duration')); self.assertIsNotNone(row['end_notice_sent_at'])
        embed=list(self.board.messages.values())[0].sent_kwargs['embed']
        self.assertIn('Ended',embed.title); self.assertNotIn('secret',str(embed.to_dict()))
        await self.runfx(self.today+datetime.timedelta(days=2))
        self.assertEqual(len(self.board.messages),1); self.member.add_roles.assert_awaited_once(); self.assertIsNone(self.member.nick)
    async def test_early_end_cleanup_precedes_board_and_does_not_reapply(self):
        rid=await self.app(self.today,self.today+datetime.timedelta(days=2)); await self.runfx(self.today)
        async def sent(**kwargs):
            self.assertIsNone(self.member.nick); self.assertNotIn(self.role,self.member.roles)
            return await self.board._send(**kwargs)
        self.board.send.side_effect=sent
        i=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=99),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.loa.manager',AsyncMock(return_value=True)), patch('cogs.loa_effects.loa_role_policy',return_value=False):
            await self.group.get_command('end').callback(self.group,i,self.member,'Back early')
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,))
        self.assertEqual((row['status'],row['end_cause']),('ended','early')); self.assertEqual(len(self.board.messages),1)
        await self.runfx(self.today); self.assertIsNone(self.member.nick); self.assertNotIn(self.role,self.member.roles); self.assertEqual(len(self.board.messages),1)
    async def test_pending_notice_retries_when_board_is_unavailable(self):
        rid=await self.app(self.today,self.today); await self.runfx(self.today)
        self.group.decision_channel.return_value=None
        await self.runfx(self.today+datetime.timedelta(days=1))
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,)); self.assertEqual(row['status'],'ended'); self.assertIsNone(row['end_notice_sent_at'])
        self.group.decision_channel.return_value=self.board
        await self.runfx(self.today+datetime.timedelta(days=1)); self.assertEqual(len(self.board.messages),1)
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,)); self.assertIsNotNone(row['end_notice_sent_at'])
    async def test_database_prevents_two_open_loas_for_same_member(self):
        import sqlite3
        await self.app(self.today,self.today)
        with self.assertRaises(sqlite3.IntegrityError):
            await self.app(self.today,self.today+datetime.timedelta(days=4))

    async def test_denial_keeps_preexisting_markers(self):
        self.member.roles=[self.role]; self.member.nick='Alex [LOA]'
        rid=await self.app(self.today,self.today+datetime.timedelta(days=1)); await self.runfx(self.today)
        await self.db.execute("UPDATE loa_applications SET status='denied' WHERE id=?",(rid,)); await self.runfx(self.today)
        self.assertIn(self.role,self.member.roles); self.assertEqual(self.member.nick,'Alex [LOA]')
    async def test_failed_cleanup_is_reported_and_retried(self):
        import discord
        await self.app(self.today,self.today); await self.runfx(self.today)
        response=SimpleNamespace(status=403,reason='Forbidden',headers={})
        self.member.remove_roles.side_effect=discord.Forbidden(response,'cannot remove')
        await self.runfx(self.today+datetime.timedelta(days=1))
        embed=list(self.board.messages.values())[0].sent_kwargs['embed']
        self.assertIn('needs attention',str(embed.to_dict()))
        self.assertIn(self.role,self.member.roles); self.assertIsNone(self.member.nick)
        self.member.remove_roles.side_effect=self.member._remove
        await self.runfx(self.today+datetime.timedelta(days=1))
        self.assertNotIn(self.role,self.member.roles); self.assertEqual(len(self.board.messages),1)
        self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_effects'))

    async def test_interrupted_pending_changes_cleaned_when_duration_ends(self):
        await self.app(self.today,self.today)
        self.member.roles=[self.role]; self.member.nick='Alex [LOA]'
        await self.db.execute("INSERT INTO loa_effects(guild_id,user_id,role_id,role_state,nick_state,base_nick) VALUES('1','10','50','pending','pending',?)",('{"nick":null,"tagged":"Alex [LOA]"}',))
        await self.runfx(self.today+datetime.timedelta(days=1))
        self.assertNotIn(self.role,self.member.roles); self.assertIsNone(self.member.nick)
