import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.tickets import TicketGroup
from cogs.giveaways import Giveaways
from core.database import Database, now_iso


class ClaimProtection(unittest.IsolatedAsyncioTestCase):
    async def test_creator_cannot_claim_even_if_manager_or_winner_host(self):
        for kind in ('general','staff_report','winner'):
            for manager_only in (0,1):
                ticket={'id':1,'status':'open','ticket_type':kind,'creator_id':'5','staff_id':None,'reopened_manager_only':manager_only}
                channel=SimpleNamespace(id=4)
                guild=SimpleNamespace(id=1)
                cog=SimpleNamespace(db=None,_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)),winner_ticket_host=AsyncMock(return_value='5'))
                group=TicketGroup(name='ticket',description='test',cog=cog)
                inter=SimpleNamespace(user=SimpleNamespace(id=5),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()))
                with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})):
                    await group.get_command('claim').callback(group,inter)
                self.assertIn('cannot claim a ticket you opened',inter.response.send_message.await_args.args[0])
                inter.response.defer.assert_not_awaited()
                cog.winner_ticket_host.assert_not_awaited()

    async def test_winner_host_equal_opener_is_not_auto_claimed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                gid=await db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','Prize','5',60,1,?)",(now_iso(),))
                gw=dict(await db.get_giveaway_by_id(gid))
                await db.reserve_winner_job(gid,'5')
                await db.register_winner_channel(gw,'5','40','50','{}')
                row=await db.fetchone("SELECT * FROM tickets WHERE channel_id='40'")
                self.assertIsNone(row['staff_id']);self.assertIsNone(row['claim_by'])
                gw['host_name']='Host';content,embed=Giveaways.winner_welcome(gw,'5')
                self.assertIn('Unclaimed',embed.description)
                self.assertNotIn('Automatically claimed by',embed.description)
            finally:
                await db.close()
