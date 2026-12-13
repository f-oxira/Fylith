import os, tempfile, unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from bot import Bot
from core.runtime_control import RuntimeControl

class V23Tests(unittest.IsolatedAsyncioTestCase):
    async def test_help_in_guild_and_denial(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,43'}):
            bot=SimpleNamespace(runtime=RuntimeControl(d),db=SimpleNamespace(execute=AsyncMock(return_value=1)),process_commands=AsyncMock())
            send=AsyncMock();m=SimpleNamespace(author=SimpleNamespace(id=42,bot=False,send=AsyncMock()),guild=SimpleNamespace(id=1),content='.su help',channel=SimpleNamespace(send=send))
            await Bot.on_message(bot,m);self.assertIn('emergencylock',str(m.author.send.await_args.kwargs['embed'].to_dict()));self.assertIn('Super User',m.author.send.await_args.kwargs['embed'].title);self.assertEqual(len(m.author.send.await_args.kwargs['view'].children),1)
            m.author.id=100;await Bot.on_message(bot,m);self.assertIn('not authorised',send.await_args.kwargs['embed'].description);self.assertNotIn('emergencylock',send.await_args.kwargs['embed'].description)
    async def test_second_operator_in_server(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,43'}):
            runtime=RuntimeControl(d);bot=SimpleNamespace(runtime=runtime,db=SimpleNamespace(execute=AsyncMock(return_value=1)),process_commands=AsyncMock())
            m=SimpleNamespace(author=SimpleNamespace(id=43,bot=False,send=AsyncMock()),guild=SimpleNamespace(id=1),content='.su emergencylock',channel=SimpleNamespace(send=AsyncMock()))
            await Bot.on_message(bot,m);self.assertTrue(runtime.emergency)
