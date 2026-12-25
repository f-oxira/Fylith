import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from core.database import Database
from core.config_store import load_config, save_config
from core.logging import LogService
from cogs.giveaways import Giveaways

class V13Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    async def test_winner_log_routes_and_no_fallback(self):
        cfg=await load_config(self.db,'1'); cfg['channels']['giveaway_log_channel_id']='20';cfg['channels']['winner_ticket_log_channel_id']='21';cfg['logs']['channel_id']='20';await save_config(self.db,'1',cfg)
        perm=lambda _:SimpleNamespace(send_messages=True)
        a=SimpleNamespace(send=AsyncMock(),permissions_for=perm);b=SimpleNamespace(send=AsyncMock(),permissions_for=perm)
        guild=SimpleNamespace(id=1,name='Server',me=SimpleNamespace(id=99),get_channel=lambda n:{20:a,21:b}.get(n))
        service=LogService(SimpleNamespace(db=self.db))
        await service.log_event(guild,'winner_ticket_created','winner')
        b.send.assert_awaited_once();a.send.assert_not_awaited()
        cfg['channels']['winner_ticket_log_channel_id']='20';await save_config(self.db,'1',cfg)
        await service.log_event(guild,'winner_ticket_created','winner');a.send.assert_not_awaited()
    async def test_ended_post_id_and_actual_winner_ping(self):
        message=SimpleNamespace(edit=AsyncMock(),clear_reactions=AsyncMock())
        channel=SimpleNamespace(fetch_message=AsyncMock(return_value=message),send=AsyncMock())
        guild=SimpleNamespace(get_channel=lambda _:channel)
        cog=Giveaways(SimpleNamespace(db=self.db))
        cfg=await load_config(self.db,'1');cfg['giveaways']['winner_notify']=False;cfg['giveaways']['host_notify']=False
        gw=dict(id=123,channel_id='2',message_id='3',host_id='4',prize='Prize',participants='["5"]')
        await cog.announce_result(guild,gw,['5'],cfg)
        self.assertEqual(message.edit.await_args.kwargs['embed'].footer.text, 'Giveaway ID: #123')
        self.assertIn('<@5>',channel.send.await_args.args[0])
        self.assertEqual([x.id for x in channel.send.await_args.kwargs['allowed_mentions'].users],[5])
