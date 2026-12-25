import os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from cogs.ticket_ping import operator_command

class OperatorPingDM(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.guild=SimpleNamespace(id=55,get_channel=lambda _:None)
        self.cog=SimpleNamespace(listing=AsyncMock(return_value='No roles'),send_panel=AsyncMock(),create_role=AsyncMock())
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda n:self.guild if n==55 else None,get_cog=lambda _:self.cog)
        self.msg=SimpleNamespace(guild=None,author=SimpleNamespace(id=42),channel=SimpleNamespace(send=AsyncMock()))
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_dm_list_uses_named_server_and_is_audited(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}): await operator_command(self.bot,self.msg,['55','list'])
        self.cog.listing.assert_awaited_once_with(self.guild)
        r=await self.db.fetchone("SELECT target,result FROM su_audit WHERE action='ping list'")
        self.assertEqual((r['target'],r['result']),('55','completed'))
    async def test_dm_send_requires_channel(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}): await operator_command(self.bot,self.msg,['55','send'])
        self.cog.send_panel.assert_not_awaited()
        self.assertIn('channel ID',self.msg.channel.send.await_args.kwargs['embed'].description)
        self.assertEqual((await self.db.fetchone("SELECT result FROM su_audit WHERE action='ping send'"))['result'],'rejected')
    async def test_explicit_other_guild_and_channel_in_server_are_validated(self):
        class Channel:
            def __init__(self,guild,id):self.guild=guild;self.id=id
        channel=Channel(self.guild,77);self.guild.get_channel=lambda n:channel if n==77 else None
        self.msg.guild=SimpleNamespace(id=66);self.msg.author.send=AsyncMock()
        self.cog.send_panel=AsyncMock(return_value=SimpleNamespace(jump_url='https://discord.com/channels/55/77/1'))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.ticket_ping.discord.TextChannel',Channel):
            await operator_command(self.bot,self.msg,['55','send','77'])
        self.cog.send_panel.assert_awaited_once_with(self.guild,channel)
        r=await self.db.fetchone("SELECT target,result FROM su_audit WHERE action='ping send'")
        self.assertEqual((r['target'],r['result']),('55:channel:77','completed'))
