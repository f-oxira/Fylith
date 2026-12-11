import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from cogs.announcement_config import policy,update,AnnouncementView
from cogs.announcements import AnnounceGroup

class FakeMember:
    def __init__(self,id):self.id=id
class FakeRole:
    def __init__(self,id,mentionable=True):self.id=id;self.mentionable=mentionable;self.mention=f'<@&{id}>'
    def is_default(self):return False
class FakeChannel:
    def __init__(self,guild):self.guild=guild;self.id=2;self.mention='<#2>';self.send=AsyncMock();self.user_permission=False;self.bot_permission=False
    def permissions_for(self,who):
        return SimpleNamespace(view_channel=True,send_messages=True,embed_links=True,mention_everyone=self.bot_permission if who is self.guild.me else self.user_permission)

class AnnouncementPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.guild=SimpleNamespace(id=1,me=object(),get_role=lambda i:FakeRole(i,False) if i==3 else None)
        self.channel=FakeChannel(self.guild)
        self.i=SimpleNamespace(guild=self.guild,user=FakeMember(4),channel=self.channel,response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        self.group=AnnounceGroup(SimpleNamespace(db=self.db))
        self.patchers=[patch('cogs.announcements.discord.Member',FakeMember),patch('cogs.announcements.discord.TextChannel',FakeChannel),patch('cogs.announcements.manager',return_value=True)]
        for p in self.patchers:p.start()
    async def asyncTearDown(self):
        for p in self.patchers:p.stop()
        await self.db.close();self.tmp.cleanup()
    async def test_defaults_and_persistence(self):
        self.assertFalse((await policy(self.db,1))['enabled'])
        await update(self.db,1,'users',['44']);await update(self.db,1,'roles',['3']);await update(self.db,1,'broadcast','here');await update(self.db,1,'enabled',1)
        self.assertEqual(await policy(self.db,1),{'enabled':True,'users':['44'],'roles':['3'],'broadcast':'here'})
        await self.group.post(self.i,self.channel,text='hello')
        allowed=self.channel.send.await_args.kwargs['allowed_mentions'];self.assertFalse(allowed.users);self.assertFalse(allowed.everyone)
    async def test_permissions_then_explicit_opt_in(self):
        await update(self.db,1,'enabled',1);await update(self.db,1,'roles',['3']);await update(self.db,1,'users',['44']);await update(self.db,1,'broadcast','here')
        await self.group.post(self.i,self.channel,text='hello',mentions=True)
        self.channel.send.assert_not_awaited();self.assertIn('Mention Everyone',self.i.followup.send.await_args.args[0])
        self.channel.bot_permission=self.channel.user_permission=True
        await self.group.post(self.i,self.channel,text='hello',mentions=True)
        kw=self.channel.send.await_args.kwargs
        self.assertEqual(kw['content'],'@here <@&3> <@44>\nhello')
        self.assertTrue(kw['allowed_mentions'].everyone);self.assertEqual([r.id for r in kw['allowed_mentions'].roles],[3]);self.assertEqual([u.id for u in kw['allowed_mentions'].users],[44])
    async def test_disabled_and_malformed_fail_closed(self):
        await self.group.post(self.i,self.channel,text='hello',mentions=True);self.channel.send.assert_not_awaited()
        await update(self.db,1,'enabled',1);await self.db.execute("UPDATE announcement_mentions SET roles='invalid'")
        self.assertFalse((await policy(self.db,1))['enabled'])
    async def test_opposite_broadcast_blocked_and_length_checked(self):
        self.channel.bot_permission=self.channel.user_permission=True
        await update(self.db,1,'enabled',1);await update(self.db,1,'broadcast','here')
        await self.group.post(self.i,self.channel,text='@everyone hello',mentions=True);self.channel.send.assert_not_awaited()
        await self.group.post(self.i,self.channel,text='a'*2000,mentions=True);self.channel.send.assert_not_awaited()
        self.assertIn('2,000',self.i.followup.send.await_args.args[0])
    async def test_menu_rechecks_auth(self):
        self.i.client=SimpleNamespace(runtime=None)
        with patch('cogs.announcement_config.can_manage_exact_config',AsyncMock(return_value=False)):
            self.assertFalse(await AnnouncementView(self.group.bot).interaction_check(self.i))
