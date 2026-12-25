import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database,now_iso
from cogs.tickets import fresh_managed_channel


class Text:
    def __init__(self,guild,id=60):self.guild=guild;self.id=id


class FreshChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.g=SimpleNamespace(id=1);self.old=Text(self.g);self.fresh=Text(self.g);self.g.fetch_channel=AsyncMock(return_value=self.fresh)
        self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1','60','general','10','open',?)",(now_iso(),))
        self.ticket=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,))
        self.patch=patch('cogs.tickets.discord.TextChannel',Text);self.patch.start()
    async def asyncTearDown(self):self.patch.stop();await self.db.close();self.tmp.cleanup()
    async def track(self,state='ready',pending=None):
        await self.db.execute("INSERT INTO ticket_category_refresh(ticket_id,guild_id,channel_id,category_id,baseline,state,updated_at,pending_claim_before) VALUES(?,'1','60','50','{}',?,0,?)",(self.tid,state,pending))
    async def test_legacy_unenrolled_channel_never_fetches_or_changes(self):
        ch,error=await fresh_managed_channel(self.db,self.g,self.old,self.ticket)
        self.assertIs(ch,self.old);self.assertIsNone(error);self.g.fetch_channel.assert_not_awaited()
    async def test_managed_channel_fetches_current_discord_state(self):
        await self.track();ch,error=await fresh_managed_channel(self.db,self.g,self.old,self.ticket)
        self.assertIs(ch,self.fresh);self.assertIsNone(error);self.g.fetch_channel.assert_awaited_once_with(60)
    async def test_pending_blocks_unclaim_and_claim_but_unclaimed_closure_can_proceed(self):
        await self.track('paused')
        ch,error=await fresh_managed_channel(self.db,self.g,self.old,self.ticket)
        self.assertIsNone(ch);self.assertIn('manager review',error);self.g.fetch_channel.assert_not_awaited()
        ch,error=await fresh_managed_channel(self.db,self.g,self.old,self.ticket,for_close=True)
        self.assertIs(ch,self.fresh);self.assertIsNone(error)
        await self.db.execute("UPDATE ticket_category_refresh SET pending_claim_before='{}' WHERE ticket_id=?",(self.tid,))
        ch,error=await fresh_managed_channel(self.db,self.g,self.old,self.ticket,for_close=True)
        self.assertIsNone(ch);self.assertIn('manager review',error)
    async def test_mismatched_channel_fails_closed(self):
        await self.track();self.g.fetch_channel.return_value=Text(self.g,id=61)
        ch,error=await fresh_managed_channel(self.db,self.g,self.old,self.ticket)
        self.assertIsNone(ch);self.assertIn('Cannot verify',error)
