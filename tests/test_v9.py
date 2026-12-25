import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_epoch, now_iso
from core.config_store import load_config, save_config
from cogs.suggestions import Suggestions, SuggestionGroup, SuggestionVoteView
from cogs.tickets import Tickets, TicketGroup
from cogs.staff import StaffGroup
from cogs.giveaways import Giveaways, GiveawayGroup, GiveawayPreview
from cogs.configuration import ConfigDashboard

class V9Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    async def test_votes_change_and_toggle_without_duplicate(self):
        sid=await self.db.execute('INSERT INTO suggestions(guild_id,author_id,content,message_id,channel_id,created_at) VALUES(?,?,?,?,?,?)',('1','9','idea','10','11',now_iso()))
        bot=SimpleNamespace(db=self.db);cog=Suggestions(bot);bot.get_cog=lambda _:cog
        message=SimpleNamespace(id=10,edit=AsyncMock())
        def inter(id): return SimpleNamespace(guild=SimpleNamespace(id=1),message=message,user=SimpleNamespace(id=id,bot=False),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        view=SuggestionVoteView(bot)
        await view.vote(inter(2),1); await view.vote(inter(3),-1); await view.vote(inter(2),-1)
        row=await self.db.fetchone('SELECT COUNT(*) n,SUM(vote) n2 FROM suggestion_votes WHERE suggestion_id=?',(sid,))
        self.assertEqual((row['n'],row['n2']),(2,-2))
        await view.vote(inter(2),-1)
        self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM suggestion_votes WHERE suggestion_id=?',(sid,)))['n'],1)
        await self.db.close(); await self.db.init()
        self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM suggestion_votes WHERE suggestion_id=?',(sid,)))['n'],1)
    async def test_inactivity_reminder_once_and_new_activity_resets(self):
        old=now_epoch()-90000
        await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,last_activity_at) VALUES(?,?,?,?,?,?,?)",('1','15','general','5','open',now_iso(),old))
        async def history(limit):
            if False: yield None
        channel=SimpleNamespace(id=15,history=history,send=AsyncMock())
        guild=SimpleNamespace(id=1,get_channel=lambda _:channel)
        bot=SimpleNamespace(db=self.db,get_guild=lambda _:guild)
        cog=Tickets(bot)
        await cog.remind_inactive_tickets(); await cog.remind_inactive_tickets()
        channel.send.assert_awaited_once()
        row=await self.db.fetchone('SELECT * FROM tickets WHERE channel_id=?',('15',)); self.assertIsNotNone(row['inactivity_reminded_at'])
        msg=SimpleNamespace(guild=guild,author=SimpleNamespace(bot=False),channel=channel,created_at=datetime.now(timezone.utc))
        await cog.on_message(msg)
        row=await self.db.fetchone('SELECT * FROM tickets WHERE channel_id=?',('15',));self.assertIsNone(row['inactivity_reminded_at'])
    async def test_missed_recent_message_prevents_reminder(self):
        await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,last_activity_at) VALUES(?,?,?,?,?,?,?)",('1','15','general','5','open',now_iso(),now_epoch()-90000))
        async def history(limit): yield SimpleNamespace(author=SimpleNamespace(bot=False),created_at=datetime.now(timezone.utc))
        channel=SimpleNamespace(id=15,history=history,send=AsyncMock()); guild=SimpleNamespace(get_channel=lambda _:channel)
        await Tickets(SimpleNamespace(db=self.db,get_guild=lambda _:guild)).remind_inactive_tickets()
        channel.send.assert_not_awaited()
    async def test_giveaway_preview_before_post_and_confirm_guard(self):
        class Text: pass
        class Member: pass
        guild=SimpleNamespace(id=1);user=Member();user.id=7;user.display_name='Staff';user.mention='<@7>'
        channel=Text();channel.mention='#test';channel.send=AsyncMock()
        interaction=SimpleNamespace(guild=guild,user=user,channel=channel,response=SimpleNamespace(send_message=AsyncMock()))
        cog=Giveaways(SimpleNamespace(db=self.db));cog._can_manage=lambda *args:True
        with patch('cogs.giveaways.discord.Member',Member),patch('cogs.giveaways.discord.TextChannel',Text):
            await cog.create_giveaway(interaction,'Prize','6m',2)
        channel.send.assert_not_awaited()
        preview=interaction.response.send_message.await_args.kwargs['view'];self.assertIsInstance(preview,GiveawayPreview)
        self.assertIn('6m',interaction.response.send_message.await_args.kwargs['embed'].description)
    def test_new_commands_registered(self):
        group=SuggestionGroup(SimpleNamespace());self.assertEqual({c.name for c in group.commands},{'channel','review-channel','submit','status','queue','mine'})
        ticket=TicketGroup(name='ticket',description='tickets'); self.assertNotIn('priority',[x.name for x in ticket.commands]);self.assertNotIn('tag',[x.name for x in ticket.commands])
        self.assertIn('check',[x.name for x in ConfigDashboard.ConfigGroup(None).commands])
        lb=StaffGroup(SimpleNamespace()).get_command('lb')
        self.assertIn('metric',[p.name for p in lb.get_command('weekly').parameters])
