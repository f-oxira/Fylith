import json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from core.database import Database,now_iso
from cogs.giveaways import Giveaways

class V27Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.gid=await self.db.execute('INSERT INTO giveaways(guild_id,prize,host_id,host_name,duration,winner_count,created_at) VALUES(?,?,?,?,?,?,?)',('1','Prize','5','Host',60,1,now_iso()))
        self.gw=dict(await self.db.get_giveaway_by_id(self.gid))
        await self.db.register_winner_channel(self.gw,'8','70','40','{}')
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_recovers_embed_and_buttons_without_reping(self):
        async def history(**kw):
            if False: yield None
        channel=SimpleNamespace(id=70,history=history,send=AsyncMock(return_value=SimpleNamespace(id=80)))
        guild=SimpleNamespace(id=1,get_channel=lambda _:channel)
        bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99));cog=Giveaways(bot)
        await cog.recover_winner_welcome(guild,self.gw,'8')
        call=channel.send.await_args.kwargs
        self.assertIn('Winner Ticket',call['embed'].title)
        self.assertIn('Automatically claimed by',call['embed'].description)
        self.assertIn('ticket:request-close',[b.custom_id for b in call['view'].children])
        self.assertFalse(call['allowed_mentions'].users);self.assertFalse(call['allowed_mentions'].roles)
        mapped=json.loads((await self.db.get_giveaway_by_id(self.gid))['winner_tickets'])
        self.assertEqual(mapped['8']['message_id'],'80')
        await cog.recover_winner_welcome(guild,self.gw,'8');channel.send.assert_awaited_once()
    async def test_finds_sent_message_in_history_instead_of_duplicate(self):
        footer=f'Ticket ID: winner-8-giveaway-{self.gid}'
        existing=SimpleNamespace(id=88,author=SimpleNamespace(id=99),embeds=[SimpleNamespace(footer=SimpleNamespace(text=footer))],components=[],edit=AsyncMock())
        async def history(**kw): yield existing
        channel=SimpleNamespace(id=70,history=history,send=AsyncMock());guild=SimpleNamespace(id=1,get_channel=lambda _:channel)
        cog=Giveaways(SimpleNamespace(db=self.db,user=SimpleNamespace(id=99)))
        await cog.recover_winner_welcome(guild,self.gw,'8');channel.send.assert_not_awaited();existing.edit.assert_awaited_once()
        self.assertEqual(json.loads((await self.db.get_giveaway_by_id(self.gid))['winner_tickets'])['8']['message_id'],'88')
    async def test_existing_winner_welcome_gets_controls_without_reposting(self):
        message=SimpleNamespace(author=SimpleNamespace(id=99),components=[],edit=AsyncMock())
        channel=SimpleNamespace(id=70,fetch_message=AsyncMock(return_value=message))
        guild=SimpleNamespace(id=1,get_channel=lambda _:channel)
        cog=Giveaways(SimpleNamespace(db=self.db,user=SimpleNamespace(id=99)))
        await cog.ensure_winner_controls(guild,{'channel_id':'70','message_id':'80'})
        view=message.edit.await_args.kwargs['view']
        self.assertIn('ticket:request-close',[x.custom_id for x in view.children])
        self.assertFalse(message.edit.await_args.kwargs['allowed_mentions'].roles)
        await cog.ensure_winner_controls(guild,{'channel_id':'70','message_id':'80'})
        channel.fetch_message.assert_awaited_once()
    async def test_existing_unknown_controls_are_never_overwritten(self):
        other=SimpleNamespace(custom_id='custom:external')
        message=SimpleNamespace(author=SimpleNamespace(id=99),components=[SimpleNamespace(children=[other])],edit=AsyncMock())
        channel=SimpleNamespace(id=70,fetch_message=AsyncMock(return_value=message));guild=SimpleNamespace(id=1,get_channel=lambda _:channel)
        cog=Giveaways(SimpleNamespace(db=self.db,user=SimpleNamespace(id=99)))
        await cog.ensure_winner_controls(guild,{'channel_id':'70','message_id':'80'})
        message.edit.assert_not_awaited()
