import unittest, os, tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from core.checks import is_operator,is_owner_or_admin,is_server_owner_or_operator
from cogs.admin_log import record_admin

class V19Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_private_env_authorization(self):
        guild=SimpleNamespace(id=1,owner_id=100,get_member=lambda _:None)
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,99'}):
            self.assertTrue(is_operator(SimpleNamespace(id=42)))
            self.assertTrue(is_owner_or_admin(guild,SimpleNamespace(id=42)))
            self.assertTrue(is_server_owner_or_operator(guild,SimpleNamespace(id=42)))
            self.assertFalse(is_server_owner_or_operator(guild,SimpleNamespace(id=43)))
    async def test_admin_logs_delivered_privately_and_stored(self):
        role=SimpleNamespace(permissions=SimpleNamespace(administrator=False))
        guild=SimpleNamespace(id=1,owner_id=100,me=SimpleNamespace(id=200),default_role=role,roles=[role],members=[],chunked=True)
        ch=SimpleNamespace(send=AsyncMock(),permissions_for=lambda _:SimpleNamespace(view_channel=False))
        guild.get_channel=lambda _:ch
        await self.db.execute('INSERT INTO admin_log_config VALUES(?,?)',('1','500'))
        bot=SimpleNamespace(db=self.db)
        self.assertTrue(await record_admin(bot,guild,SimpleNamespace(id=4),SimpleNamespace(id=5),'add','tickets',2,'Completed'))
        ch.send.assert_awaited_once();row=await self.db.fetchone('SELECT * FROM admin_command_attempts WHERE guild_id=?',('1',));self.assertEqual(row['result'],'Completed')
        ch.permissions_for=lambda _:SimpleNamespace(view_channel=True)
        self.assertFalse(await record_admin(bot,guild,SimpleNamespace(id=4),SimpleNamespace(id=5),'remove','tickets',1,'Denied'))
        self.assertEqual(ch.send.await_count,1)
    async def test_no_admin_log_channel_no_fallback(self):
        self.assertFalse(await record_admin(SimpleNamespace(db=self.db),SimpleNamespace(id=3),SimpleNamespace(id=4),SimpleNamespace(id=5),'add','tickets',1,'Completed'))
        self.assertIsNotNone(await self.db.fetchone('SELECT * FROM admin_command_attempts WHERE guild_id=?',('3',)))
