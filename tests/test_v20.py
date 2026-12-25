import unittest, os, tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from cogs.admin_log import AdminLogGroup, record_admin

class O:
    def __init__(self,id): self.id=id
class V20Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self): self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_setup_does_not_add_operator_overwrites(self):
        everyone=O(1);botmember=O(2);channel=SimpleNamespace(id=123,mention='<#123>')
        guild=SimpleNamespace(id=1,owner_id=10,default_role=everyone,me=botmember,get_channel=lambda _:None,create_text_channel=AsyncMock(return_value=channel))
        interaction=SimpleNamespace(guild=guild,user=O(10),response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        group=AdminLogGroup(SimpleNamespace(db=self.db))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,99'}): await group.setup.callback(group,interaction)
        overwrites=guild.create_text_channel.await_args.kwargs['overwrites']
        self.assertEqual({x.id for x in overwrites},{1,2})
    async def test_operator_access_is_not_accepted_for_delivery(self):
        role=SimpleNamespace(permissions=SimpleNamespace(administrator=False))
        operator=SimpleNamespace(id=42,guild_permissions=SimpleNamespace(administrator=False))
        ch=SimpleNamespace(send=AsyncMock(),permissions_for=lambda obj:SimpleNamespace(view_channel=obj is operator))
        guild=SimpleNamespace(id=1,owner_id=10,me=O(2),default_role=role,roles=[role],members=[operator],chunked=True,get_channel=lambda _:ch)
        await self.db.execute('INSERT INTO admin_log_config VALUES(?,?)',('1','3'))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            sent=await record_admin(SimpleNamespace(db=self.db),guild,O(4),O(5),'add','tickets',1,'Completed')
        self.assertFalse(sent);ch.send.assert_not_awaited()
