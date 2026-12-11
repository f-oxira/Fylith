import os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.database import Database
from cogs.operator_admin import adjust

class V24Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.target=SimpleNamespace(id=5,bot=False)
        self.guild=SimpleNamespace(id=1,get_member=lambda n:self.target if n==5 else None)
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=999),get_guild=lambda n:self.guild if n==1 else None,storage=SimpleNamespace(sync_database=AsyncMock()))
        self.message=SimpleNamespace(author=SimpleNamespace(id=42),channel=SimpleNamespace(send=AsyncMock()))
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_operator_adjusts_only_selected_server_and_audits(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,43'}),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)) as audit:
            await adjust(self.bot,self.message,['admin','add','tickets','1','5','3'])
        row=(await self.db.staff_activity('1','999'))[0]
        self.assertEqual((row['weekly_tickets'],row['total_tickets']),(3,3))
        self.assertEqual(await self.db.staff_activity('2','999'),[])
        self.assertEqual(audit.await_args.args[-1],'Completed')
    async def test_denies_unlisted_even_with_direct_invocation(self):
        self.message.author.id=77
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,43'}):
            await adjust(self.bot,self.message,['admin','add','tickets','1','5','3'])
        self.assertEqual(await self.db.staff_activity('1','999'),[])
        self.assertIn('not authorised',self.message.channel.send.await_args.kwargs['embed'].description)
    async def test_negative_rejection_and_audit(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)) as audit:
            await adjust(self.bot,self.message,['admin','remove','gw','1','5','1'])
        self.assertIn('Rejected',audit.await_args.args[-1]);self.assertEqual(await self.db.staff_activity('1','999'),[])
