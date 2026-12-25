import os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.runtime_control import RuntimeControl, allow_interaction
from bot import Bot

class V22Tests(unittest.IsolatedAsyncioTestCase):
    async def test_state_persistence_and_modes(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            r=RuntimeControl(d);r.set('maintenance',True);r.set('emergency',True)
            self.assertTrue(r.blocked(SimpleNamespace(id=10)));self.assertFalse(r.blocked(SimpleNamespace(id=42)))
            b=RuntimeControl(d);b.load();b.set('emergency',False);self.assertTrue(b.maintenance);self.assertTrue(b.blocked(SimpleNamespace(id=10)))
            self.assertIn('enabled',(Path(d)/'emergency-incidents.log').read_text())
    async def test_interaction_denied_and_operator_allowed(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            r=RuntimeControl(d);r.set('maintenance',True)
            i=SimpleNamespace(client=SimpleNamespace(runtime=r),user=SimpleNamespace(id=9),response=SimpleNamespace(send_message=AsyncMock()))
            self.assertFalse(await allow_interaction(i));i.response.send_message.assert_awaited_once()
            i.user.id=42;self.assertTrue(await allow_interaction(i))
    async def test_prefix_dm_auth_and_modes(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            runtime=RuntimeControl(d);bot=SimpleNamespace(runtime=runtime,db=SimpleNamespace(execute=AsyncMock(return_value=1)),process_commands=AsyncMock())
            send=AsyncMock();m=SimpleNamespace(author=SimpleNamespace(id=42,bot=False),guild=None,content='.su maintenance on',channel=SimpleNamespace(send=send))
            with patch('cogs.operator_dashboard.open_dashboard',AsyncMock()) as dashboard:
                await Bot.on_message(bot,m);self.assertFalse(runtime.maintenance);dashboard.assert_awaited_once()
                m.author.id=100;m.content='.su maintenance off';await Bot.on_message(bot,m);self.assertFalse(runtime.maintenance)
                m.author.id=42;m.guild=SimpleNamespace(id=1);await Bot.on_message(bot,m);self.assertFalse(runtime.maintenance)
                self.assertEqual(dashboard.await_count,2)
    async def test_restart_calls_close_then_exec(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            bot=SimpleNamespace(runtime=RuntimeControl(d),db=SimpleNamespace(execute=AsyncMock(return_value=1)),close=AsyncMock(),process_commands=AsyncMock())
            m=SimpleNamespace(author=SimpleNamespace(id=42,bot=False),guild=None,content='.su restart',channel=SimpleNamespace(send=AsyncMock()))
            with patch('bot.os.execv') as call:
                await Bot.on_message(bot,m)
            bot.close.assert_awaited_once();call.assert_called_once()
