import os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.database import Database
from cogs.operator_admin import adjust

class NegativeOverride(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        target=SimpleNamespace(id=5,bot=False);self.guild=SimpleNamespace(id=1,get_member=lambda _:target)
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=999),get_guild=lambda _:self.guild,storage=SimpleNamespace(sync_database=AsyncMock()))
        self.msg=SimpleNamespace(author=SimpleNamespace(id=42,send=AsyncMock()),guild=self.guild,channel=SimpleNamespace(send=AsyncMock()))
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_override_is_explicit_and_persistent(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)) as audit:
            await adjust(self.bot,self.msg,['admin','remove','gw','5','3'])
            self.assertEqual(await self.db.staff_activity('1','999'),[])
            await adjust(self.bot,self.msg,['admin','remove','gw','5','3','-000'])
            self.assertIn('override',audit.await_args.args[-1])
        row=(await self.db.staff_activity('1','999'))[0];self.assertEqual((row['total_giveaways'],row['weekly_giveaways']),(-3,-3))
        await self.db.close();await self.db.init()
        self.assertEqual((await self.db.staff_activity('1','999'))[0]['total_giveaways'],-3)
        await self.db.reset_staff_weekly('1')
        row=(await self.db.staff_activity('1','999'))[0];self.assertEqual((row['total_giveaways'],row['weekly_giveaways']),(-3,0))
    async def test_tickets_override_records_event(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)):
            await adjust(self.bot,self.msg,['admin','remove','tickets','5','2','-000'])
        row=(await self.db.staff_activity('1','999'))[0];self.assertEqual((row['total_tickets'],row['weekly_tickets']),(-2,-2))
        event=await self.db.fetchone("SELECT delta FROM ticket_action_events WHERE guild_id='1' AND actor_id='5' AND action='adjustment'")
        self.assertEqual(event['delta'],-2)
    async def test_override_audit_is_single_and_targets_member(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)):
            await adjust(self.bot,self.msg,['admin','remove','gw','5','2','-000'])
        records=await self.db.fetchall("SELECT * FROM su_audit WHERE action='admin remove gw -000'")
        self.assertEqual(len(records),1)
        self.assertEqual((records[0]['operator_id'],records[0]['target'],records[0]['result']),('42','1:5','completed'))
    async def test_unexpected_database_failure_marks_su_audit_failed(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch.object(self.db,'adjust_staff_activity',AsyncMock(side_effect=RuntimeError('failure'))),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)):
            with self.assertRaises(RuntimeError): await adjust(self.bot,self.msg,['admin','add','gw','5','2'])
        row=await self.db.fetchone("SELECT result FROM su_audit WHERE action='admin add gw'")
        self.assertEqual(row['result'],'failed')
    async def test_invalid_request_audited_once_without_raw_arguments(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await adjust(self.bot,self.msg,['admin','invalid','password-secret'])
        rows=await self.db.fetchall('SELECT * FROM su_audit')
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['action'],rows[0]['result']),('admin','rejected'))
        self.assertNotIn('password-secret',str(dict(rows[0])))
    async def test_adjustment_rolls_back_if_operator_audit_is_invalid(self):
        with self.assertRaises(ValueError):
            await self.db.adjust_staff_activity('1','5','42','giveaways',2,'999',operator_audit_id=99999)
        self.assertEqual(await self.db.staff_activity('1','999'),[])
        self.assertEqual(await self.db.fetchall('SELECT * FROM staff_adjustment_audit'),[])
