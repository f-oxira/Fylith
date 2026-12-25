import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database,now_epoch,now_iso
from cogs.giveaways import Giveaways,GiveawayGroup

class GiveawayEditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.channel=SimpleNamespace(id=4,fetch_message=AsyncMock())
        self.guild=SimpleNamespace(id=1,get_channel=lambda _:self.channel)
        self.bot=SimpleNamespace(db=self.db,log_event=AsyncMock());self.cog=Giveaways(self.bot)
        self.group=GiveawayGroup(name='gw',description='test',cog=self.cog)
        self.patchers=[patch('cogs.giveaways.discord.Member',SimpleNamespace),patch('cogs.giveaways.load_config',AsyncMock(return_value={})),patch.object(self.cog,'_can_manage',return_value=True)]
        for p in self.patchers:p.start()
    async def asyncTearDown(self):
        for p in reversed(self.patchers):p.stop()
        await self.db.close();self.tmp.cleanup()
    def interaction(self,uid=7):
        return SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=uid),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock(),edit_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def preview(self,scope,id,**kw):
        i=self.interaction();await self.group.get_command('edit').callback(self.group,i,discord.app_commands.Choice(name=scope,value=scope),id,**kw)
        return i.response.send_message.await_args.kwargs['view']
    async def test_schedule_edit_and_stale_confirmation(self):
        jid=await self.db.execute("INSERT INTO scheduled_giveaways(guild_id,host_id,channel_id,prize,duration,winner_count,start_at,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",('1','7','4','old',600,1,now_epoch()+1000,'scheduled',now_iso()))
        view=await self.preview('scheduled',jid,prize='new',duration='2h',winners=3)
        intr=self.interaction();await view.confirm.callback(intr)
        row=await self.db.fetchone('SELECT * FROM scheduled_giveaways WHERE id=?',(jid,));self.assertEqual((row['prize'],row['duration'],row['winner_count']),('new',7200,3))
        view=await self.preview('scheduled',jid,prize='stale')
        await self.db.execute("UPDATE scheduled_giveaways SET status='posting' WHERE id=?",(jid,))
        intr=self.interaction();await view.confirm.callback(intr)
        self.assertIn('changed or started',intr.followup.send.await_args.args[0]);self.assertEqual((await self.db.fetchone('SELECT prize FROM scheduled_giveaways WHERE id=?',(jid,)))['prize'],'new')
    async def test_active_edit_updates_message_and_end(self):
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,host_id,host_name,channel_id,message_id,prize,duration,winner_count,status,ends_at_epoch,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",('1','7','host','4','80','old',600,1,'active',now_epoch()+600,now_iso()))
        old=discord.Embed(description='old');message=SimpleNamespace(embeds=[old],edit=AsyncMock());self.channel.fetch_message.return_value=message
        view=await self.preview('active',gid,prize='new',duration='2h',winners=2)
        intr=self.interaction();await view.confirm.callback(intr)
        row=await self.db.fetchone('SELECT * FROM giveaways WHERE id=?',(gid,));self.assertEqual((row['prize'],row['duration'],row['winner_count']),('new',7200,2))
        self.assertGreaterEqual(row['ends_at_epoch'],now_epoch()+7198);self.assertIn('new',message.edit.await_args.kwargs['embed'].description)
    async def test_operator_must_be_preview_owner_and_currently_authorised(self):
        jid=await self.db.execute("INSERT INTO scheduled_giveaways(guild_id,host_id,channel_id,prize,duration,winner_count,start_at,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",('1','7','4','old',600,1,now_epoch()+1000,'scheduled',now_iso()))
        view=await self.preview('scheduled',jid,prize='new')
        i=self.interaction(8);await view.confirm.callback(i);self.assertIn('Only the requester',i.response.send_message.await_args.args[0])
        self.cog._can_manage.return_value=False
        i=self.interaction();await view.confirm.callback(i);self.assertIn('permission required',i.response.send_message.await_args.args[0])
        self.assertEqual((await self.db.fetchone('SELECT prize FROM scheduled_giveaways WHERE id=?',(jid,)))['prize'],'old')
    async def test_expired_worker_rechecks_changed_end_under_lock(self):
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,host_id,host_name,channel_id,message_id,prize,duration,winner_count,status,ends_at_epoch,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",('1','7','host','4','80','old',600,1,'active',now_epoch()+600,now_iso()))
        stale={'id':gid,'status':'active','ends_at_epoch':now_epoch()-1}
        self.cog._complete_giveaway_locked=AsyncMock()
        result=await self.cog.complete_giveaway(self.guild,stale,{},due_only=True)
        self.assertEqual(result[1],'not yet due');self.cog._complete_giveaway_locked.assert_not_awaited()
    async def test_preview_cannot_change_another_hosts_giveaway(self):
        jid=await self.db.execute("INSERT INTO scheduled_giveaways(guild_id,host_id,channel_id,prize,duration,winner_count,start_at,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",('1','9','4','old',600,1,now_epoch()+1000,'scheduled',now_iso()))
        i=self.interaction()
        with patch('cogs.giveaways.is_manager_plus',return_value=False):
            await self.group.get_command('edit').callback(self.group,i,discord.app_commands.Choice(name='scheduled',value='scheduled'),jid,prize='new')
        self.assertIn('Only the host or Manager+',i.response.send_message.await_args.args[0])
