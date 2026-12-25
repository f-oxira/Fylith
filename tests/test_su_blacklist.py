import os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from cogs.operator_blacklist import run

class BlacklistTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.member=SimpleNamespace(id=5,send=AsyncMock())
        self.guild=SimpleNamespace(id=1,name='Server',get_member=lambda _:self.member,get_role=lambda _:None)
        self.msg=SimpleNamespace(author=SimpleNamespace(id=42,send=AsyncMock()),guild=self.guild,channel=SimpleNamespace(send=AsyncMock()))
        self.bot=SimpleNamespace(db=self.db,log_event=AsyncMock(),storage=SimpleNamespace(sync_database=AsyncMock()))
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_add_and_remove_are_audited_and_isolated(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await run(self.bot,self.msg,['tickets','add','user','5','Reason'])
            self.assertIsNotNone(await self.db.fetchone("SELECT * FROM ticket_blacklist WHERE guild_id='1' AND user_id='5'"))
            self.assertIsNone(await self.db.fetchone("SELECT * FROM giveaway_blacklist WHERE guild_id='1' AND user_id='5'"))
            await run(self.bot,self.msg,['tickets','remove','user','5'])
            self.assertIsNone(await self.db.fetchone("SELECT * FROM ticket_blacklist WHERE guild_id='1' AND user_id='5'"))
            self.assertEqual(len(await self.db.fetchall('SELECT * FROM su_audit')),2)
            self.assertIsNotNone(self.msg.channel.send.await_args.kwargs['embed'])
    async def test_unauthorised_cannot_modify(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'43'}):
            await run(self.bot,self.msg,['gw','add','user','5','Reason'])
        self.assertEqual(await self.db.fetchall('SELECT * FROM giveaway_blacklist'),[])
    async def test_role_scope_and_missing_reason(self):
        role=SimpleNamespace(id=22,is_default=lambda:False)
        self.guild.get_role=lambda n: role if n==22 else None
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await run(self.bot,self.msg,['gw','add','role','22'])
            self.assertEqual(await self.db.fetchall('SELECT * FROM role_blacklist'),[])
            await run(self.bot,self.msg,['gw','add','role','22','Misuse'])
            row=await self.db.fetchone('SELECT * FROM role_blacklist');self.assertEqual((row['role_id'],row['system']),('22','giveaway'))
            await run(self.bot,self.msg,['gw','remove','role','22'])
            self.assertEqual(await self.db.fetchall('SELECT * FROM role_blacklist'),[])
    async def test_user_mentions_and_role_mentions_cannot_be_confused(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await run(self.bot,self.msg,['tickets','add','user','<@&5>','Reason'])
        self.assertEqual(await self.db.fetchall('SELECT * FROM ticket_blacklist'),[])
    async def test_dm_server_id_targets_selected_server(self):
        self.msg.guild=None
        self.bot.get_guild=lambda n:self.guild if n==1 else None
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await run(self.bot,self.msg,['1','tickets','add','user','5','Reason'])
        self.assertIsNotNone(await self.db.fetchone("SELECT * FROM ticket_blacklist WHERE guild_id='1' AND user_id='5'"))
    async def test_dm_list_and_check_are_audited(self):
        self.msg.guild=None;self.bot.get_guild=lambda n:self.guild if n==1 else None
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await run(self.bot,self.msg,['1','tickets','list'])
            await run(self.bot,self.msg,['1','tickets','check','user','5'])
        rows=await self.db.fetchall('SELECT action,target,result FROM su_audit ORDER BY id')
        self.assertEqual([(r['action'],r['target'],r['result']) for r in rows],[('blacklist ticket list','1','completed'),('blacklist ticket check','1:5','completed')])
