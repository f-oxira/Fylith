import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from core.database import Database, now_epoch, now_iso
from cogs.giveaways import GiveawayEntryView
from cogs.tickets import TicketPanelButton

class VersionFiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Database(str(Path(self.tmp.name)/'db.sqlite'))
        await self.db.init()
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    async def test_migration_and_persisted_deadline(self):
        await self.db.execute("INSERT INTO tickets (guild_id,channel_id,ticket_type,creator_id,status,created_at,close_due_at) VALUES (?,?,?,?,?,?,?)", ('1','10','general','2','open',now_iso(),now_epoch()-1))
        await self.db.close(); await self.db.init()
        rows=await self.db.fetchall("SELECT * FROM tickets WHERE status='open' AND close_due_at <= ?", (now_epoch(),))
        self.assertEqual(len(rows),1)
    async def test_blacklisted_giveaway_button_fails_private(self):
        await self.db.execute("INSERT INTO giveaways (guild_id,prize,host_id,host_name,message_id,channel_id,duration,winner_count,ends_at_epoch,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", ('1','Prize','3','Host','11','10',100,1,now_epoch()+100,now_iso()))
        cog=SimpleNamespace(db=self.db,_is_giveaway_blacklisted=AsyncMock(return_value=True))
        bot=SimpleNamespace(get_cog=lambda _:cog)
        interaction=SimpleNamespace(guild=SimpleNamespace(id=1),message=SimpleNamespace(id=11),user=SimpleNamespace(id=2),response=SimpleNamespace(send_message=AsyncMock()))
        await GiveawayEntryView(bot).change_entry(interaction,True)
        interaction.response.send_message.assert_awaited_once_with('You are blacklisted from this action.',ephemeral=True)
        self.assertEqual((await self.db.get_giveaway_by_message(11))['participants'],'[]')
    async def test_ticket_blacklist_before_modal(self):
        from core.config_store import load_config, save_config
        cfg=await load_config(self.db,'1');cfg['channels']['general_panel_channel_id']='10';await save_config(self.db,'1',cfg)
        await self.db.execute('INSERT INTO ticket_blacklist (guild_id,user_id,staff_id,added_at) VALUES (?,?,?,?)',('1','2','3',now_iso()))
        response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock())
        inter=SimpleNamespace(guild=SimpleNamespace(id=1),channel_id=10,user=SimpleNamespace(id=2),response=response)
        await TicketPanelButton('general',SimpleNamespace(db=self.db)).callback(inter)
        response.send_message.assert_awaited_once_with('You are blacklisted from this action.',ephemeral=True)
        response.send_modal.assert_not_awaited()
