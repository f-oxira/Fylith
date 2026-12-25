import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs.giveaways import Giveaways
from cogs.tickets import Tickets
from core.config_store import DEFAULT_CONFIG
from copy import deepcopy

class V16Tests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_log_mentions_winners(self):
        bot=SimpleNamespace(db=SimpleNamespace(execute=AsyncMock()), log_event=AsyncMock(),storage=SimpleNamespace(sync_database=AsyncMock()))
        cog=Giveaways(bot);cog.select_winners=AsyncMock(return_value=['123','456']);cog.announce_result=AsyncMock()
        cfg=deepcopy(DEFAULT_CONFIG);cfg['giveaways']['auto_winner_tickets']=False
        gw={'id':1,'participants':'[]','winner_count':2,'host_id':'5','prize':'Prize'}
        await cog._complete_giveaway_locked(SimpleNamespace(id=9),gw,cfg)
        fields=dict(bot.log_event.await_args.kwargs['fields'])
        self.assertEqual(fields['Winners'],'<@123>, <@456>')
    async def test_closed_log_has_opener(self):
        bot=SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(return_value=None),execute=AsyncMock(),execute_changed=AsyncMock(),close_ticket_record=AsyncMock(return_value=True)),log_event=AsyncMock())
        cog=Tickets(bot);cog._get_ticket_from_channel=AsyncMock(return_value={'id':1,'status':'open','creator_id':'123','ticket_type':'general','subject':'hi'})
        cog.generate_transcript=AsyncMock(return_value=('transcript','file','ok'));cog._upload_transcript_to_channel=AsyncMock(return_value=None)
        guild=SimpleNamespace(id=1,default_role=object(),me=None,get_member=lambda _:None,get_role=lambda _:None,roles=[])
        channel=SimpleNamespace(id=50,name='ticket',topic=None,overwrites={},edit=AsyncMock(),send=AsyncMock());member=SimpleNamespace(id=77,mention='<@77>')
        with patch('cogs.tickets.load_config',AsyncMock(return_value=deepcopy(DEFAULT_CONFIG))):
            await cog.close_ticket(guild,channel,member)
        self.assertEqual(dict(bot.log_event.await_args.kwargs['fields'])['Opened by'],'<@123>')
