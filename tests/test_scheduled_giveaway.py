import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database,now_iso,now_epoch
from cogs.giveaways import Giveaways

class ScheduledGiveawayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.host=SimpleNamespace(id=7,display_name='Host',mention='<@7>')
        self.channel=SimpleNamespace(id=4,send=AsyncMock(return_value=SimpleNamespace(id=80)))
        self.guild=SimpleNamespace(id=1,get_channel=lambda _:self.channel,get_member=lambda _:self.host)
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda _:self.guild,storage=SimpleNamespace(sync_database=AsyncMock()),log_event=AsyncMock())
        self.cog=Giveaways(self.bot)
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def job(self):
        return await self.db.execute("INSERT INTO scheduled_giveaways(guild_id,host_id,channel_id,prize,duration,winner_count,start_at,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",('1','7','4','Prize',600,1,now_epoch()-1,'scheduled',now_iso()))
    async def test_scheduled_post_persists_and_does_not_duplicate(self):
        job=await self.job()
        with patch('cogs.giveaways.load_config',AsyncMock(return_value={})),patch.object(self.cog,'_can_manage',return_value=True):
            await self.cog.start_scheduled_giveaways();await self.cog.start_scheduled_giveaways()
        self.channel.send.assert_awaited_once()
        row=await self.db.fetchone('SELECT * FROM scheduled_giveaways WHERE id=?',(job,))
        self.assertEqual(row['status'],'started')
        gw=await self.db.fetchone('SELECT * FROM giveaways WHERE id=?',(row['giveaway_id'],))
        self.assertEqual((gw['status'],gw['message_id']),('active','80'))
        self.assertIn('<t:',self.channel.send.await_args.kwargs['embed'].description)
    async def test_uncertain_send_is_not_retried(self):
        job=await self.job()
        self.channel.send.side_effect=discord.HTTPException(SimpleNamespace(status=500,reason='error'),'failure')
        with patch('cogs.giveaways.load_config',AsyncMock(return_value={})),patch.object(self.cog,'_can_manage',return_value=True):
            await self.cog.start_scheduled_giveaways();await self.cog.start_scheduled_giveaways()
        self.channel.send.assert_awaited_once()
        row=await self.db.fetchone('SELECT * FROM scheduled_giveaways WHERE id=?',(job,))
        self.assertEqual(row['status'],'posting')
    async def test_recover_uncertain_post_requires_matching_bot_message(self):
        from cogs.giveaways import GiveawayGroup
        jid=await self.job()
        await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,host_name,channel_id,duration,winner_count,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",('1','Prize','7','Host','4',600,1,'starting',now_iso()))
        gw=await self.db.fetchone("SELECT id FROM giveaways WHERE status='starting'")
        await self.db.execute("UPDATE scheduled_giveaways SET status='posting',giveaway_id=? WHERE id=?",(gw['id'],jid))
        self.bot.user=SimpleNamespace(id=99)
        embed=discord.Embed(title='Giveaway');embed.set_footer(text=f"Giveaway ID: #{gw['id']}")
        self.channel.fetch_message=AsyncMock(return_value=SimpleNamespace(author=SimpleNamespace(id=99),embeds=[embed]))
        group=GiveawayGroup(name='gw',description='test',cog=self.cog)
        i=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=7),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.giveaways.discord.Member',SimpleNamespace),patch('cogs.giveaways.load_config',AsyncMock(return_value={})),patch('cogs.giveaways.is_manager_plus',return_value=True):
            await group.get_command('resolve-schedule').callback(group,i,jid,'80')
        self.assertEqual((await self.db.fetchone('SELECT status FROM scheduled_giveaways WHERE id=?',(jid,)))['status'],'started')
        row=await self.db.fetchone('SELECT status,message_id FROM giveaways WHERE id=?',(gw['id'],));self.assertEqual((row['status'],row['message_id']),('active','80'))
