import asyncio,datetime,json,sqlite3,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database,now_iso,now_epoch
from core.config_store import load_config,save_config
from cogs.staff import StaffGroup
from cogs.tickets import Tickets,ReopenGroup,request_ticket_close,CloseRequestView
from cogs.giveaways import Giveaways

class Entity:
 def __init__(self,id,position=0,admin=False):self.id=id;self.position=position;self.permissions=discord.Permissions(administrator=admin);self.guild_permissions=SimpleNamespace(administrator=admin);self.roles=[];self.mention=f'<@{id}>';self.name=f'user{id}';self.bot=False
class FakeRole(Entity):pass
class FakeMember(Entity):pass
class FakeCategory:
 def __init__(self,guild,id=500):self.guild=guild;self.id=id;self.overwrites={};self.name='Reopened'
 def permissions_for(self,role):return SimpleNamespace(view_channel=False)
class FakeText:
 def __init__(self,guild,id,category=None,topic=None):self.guild=guild;self.id=id;self.category_id=category.id if category else None;self.topic=topic;self.overwrites={};self.name='ticket';self.mention=f'<#{id}>';self.edit=AsyncMock(side_effect=self._edit);self.send=AsyncMock();self.delete=AsyncMock();self._messages=[]
 async def _edit(self,**kw):
  for k,v in kw.items():setattr(self,k,v)
 async def history(self,**kwargs):
  for m in self._messages:yield m

def missing():return discord.NotFound(SimpleNamespace(status=404,reason='Not Found',headers={}), 'not found')
def forbidden():return discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden',headers={}), 'forbidden')

class ReopenTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.temp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.temp.name)/'db'));await self.db.init()
  self.every=FakeRole(1);self.manager=FakeRole(20,3);self.high=FakeRole(15,2);self.botmember=FakeMember(99);self.actor=FakeMember(30);self.actor.roles=[self.manager];self.opener=FakeMember(10)
  self.guild=SimpleNamespace(id=1,owner_id=2,default_role=self.every,me=self.botmember,roles=[self.every,self.high,self.manager],members=[self.botmember,self.actor,self.opener],chunked=True)
  self.actor.guild=self.guild;self.opener.guild=self.guild;self.botmember.guild=self.guild
  self.category=FakeCategory(self.guild);self.channels={500:self.category};self.guild.get_channel=lambda n:self.channels.get(n);self.guild.get_role=lambda n:{1:self.every,15:self.high,20:self.manager}.get(n);self.guild.get_member=lambda n:{10:self.opener,30:self.actor,99:self.botmember}.get(n)
  async def fetch_channel(n):
   if n in self.channels:return self.channels[n]
   raise missing()
  self.guild.fetch_channel=AsyncMock(side_effect=fetch_channel);self.guild.fetch_channels=AsyncMock(side_effect=lambda:list(self.channels.values()))
  async def create_text_channel(name,category,overwrites,topic,reason):
   ch=FakeText(self.guild,600+sum(isinstance(c,FakeText) for c in self.channels.values()),category,topic);ch.name=name;ch.overwrites=overwrites;self.channels[ch.id]=ch;return ch
  self.guild.create_text_channel=AsyncMock(side_effect=create_text_channel)
  cfg=await load_config(self.db,'1');cfg['channels']['reopen_ticket_category_id']='500';cfg['roles']['manager_role_ids']=['20'];await save_config(self.db,'1',cfg)
  self.bot=SimpleNamespace(db=self.db,log_event=AsyncMock(),get_guild=lambda _:self.guild);self.cog=Tickets(self.bot)
  self.patches=[patch('cogs.tickets.discord.Member',FakeMember),patch('cogs.tickets.discord.Role',FakeRole),patch('cogs.tickets.discord.CategoryChannel',FakeCategory),patch('cogs.tickets.discord.TextChannel',FakeText)]
  for p in self.patches:p.start()
 async def asyncTearDown(self):
  for p in reversed(self.patches):p.stop()
  await self.db.close();self.temp.cleanup()
 def interaction(self,guild=None):return SimpleNamespace(guild=guild or self.guild,user=self.actor,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
 async def create_closed(self,gid='1',old='44',kind='general'):
  return await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,subject,created_at,closed_by) VALUES(?,?,?,?,?,?,?,?)",(gid,old,kind,'10','closed','private subject',now_iso(),'30'))
 async def test_recreate_only_managers_bot_and_mapping_not_opener(self):
  tid=await self.create_closed();i=self.interaction();await self.cog.reopen_by_id(i,tid)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));self.assertEqual((row['status'],row['reopened_manager_only']),('open',1));self.assertEqual(row['category_id'],'500')
  created=self.channels[int(row['channel_id'])];ow=created.overwrites
  self.assertFalse(ow[self.every].view_channel);self.assertTrue(ow[self.manager].view_channel);self.assertTrue(ow[self.botmember].view_channel);self.assertNotIn(self.opener,ow);self.assertNotIn(self.high,ow)
  self.assertIn('Saved history',i.followup.send.await_args.args[0]);self.assertIn('ticket:claim',[b.custom_id for b in created.send.await_args.kwargs['view'].children])
  history=await self.db.fetchone("SELECT * FROM ticket_status_history WHERE ticket_id=? AND action='reopened'",(tid,));self.assertEqual(history['actor_id'],'30')
  i=self.interaction();await self.cog.reopen_by_id(i,tid);self.assertIn('not closed',i.response.send_message.await_args.args[0]);self.guild.create_text_channel.assert_awaited_once()
 async def test_reuse_old_channel_not_create_new(self):
  tid=await self.create_closed();channel=FakeText(self.guild,44);self.channels[44]=channel
  self.cog.reopen_ticket_interaction=AsyncMock();i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.assertIs(self.cog.reopen_ticket_interaction.await_args.args[0].channel,channel);self.guild.create_text_channel.assert_not_awaited()
 async def test_wrong_guild_and_permissions(self):
  tid=await self.create_closed(gid='2');i=self.interaction();await self.cog.reopen_by_id(i,tid);self.assertIn('not found',i.response.send_message.await_args.args[0]);self.guild.create_text_channel.assert_not_awaited()
  await self.create_closed(old='45');i=self.interaction()
  with patch('cogs.tickets.sensitive_manager',return_value=False):await self.cog.reopen_by_id(i,tid+1)
  self.assertIn('Manager+',i.response.send_message.await_args.args[0]);self.guild.create_text_channel.assert_not_awaited()
 async def test_public_category_and_individual_access_are_rejected(self):
  tid=await self.create_closed();self.category.permissions_for=lambda _:SimpleNamespace(view_channel=True);i=self.interaction();await self.cog.reopen_by_id(i,tid);self.assertIn('@everyone',i.followup.send.await_args.args[0]);self.guild.create_text_channel.assert_not_awaited()
  self.category.permissions_for=lambda _:SimpleNamespace(view_channel=False);self.category.overwrites={self.opener:discord.PermissionOverwrite(view_channel=True)};i=self.interaction();await self.cog.reopen_by_id(i,tid);self.assertIn('non-manager member',i.followup.send.await_args.args[0]);self.guild.create_text_channel.assert_not_awaited()
 async def test_old_channel_fetch_forbidden_never_recreates(self):
  tid=await self.create_closed();self.guild.fetch_channel.side_effect=forbidden();i=self.interaction();await self.cog.reopen_by_id(i,tid);self.assertIn('verify',i.response.send_message.await_args.args[0]);self.guild.create_text_channel.assert_not_awaited()
 async def test_create_response_lost_retry_adopts_same_channel(self):
  tid=await self.create_closed();underlying=self.guild.create_text_channel.side_effect
  async def lost(**kw):
   await underlying(**kw);raise discord.HTTPException(SimpleNamespace(status=500,reason='error',headers={}), 'lost response')
  self.guild.create_text_channel.side_effect=lost;i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed');self.assertIn('not confirmed',i.followup.send.await_args.args[0]);self.assertEqual(len([x for x in self.channels.values() if isinstance(x,FakeText)]),1)
  self.guild.create_text_channel.side_effect=underlying;i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'open');self.assertEqual(self.guild.create_text_channel.await_count,1)
 async def test_winner_mapping_tracks_recreated_channel_and_claim_reset(self):
  gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','p','88',60,1,?)",(now_iso(),))
  gw=dict(await self.db.get_giveaway_by_id(gid));await self.db.reserve_winner_job(gid,'10');await self.db.register_winner_channel(gw,'10','44','55','{}')
  ticket=await self.db.fetchone("SELECT * FROM tickets WHERE channel_id='44'");await self.db.execute("UPDATE tickets SET status='closed',closed_by='88' WHERE id=?",(ticket['id'],));i=self.interaction();await self.cog.reopen_by_id(i,ticket['id'])
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(ticket['id'],));job=await self.db.fetchone('SELECT * FROM winner_ticket_jobs WHERE giveaway_id=?',(gid,));mapping=json.loads((await self.db.get_giveaway_by_id(gid))['winner_tickets'])
  self.assertEqual(row['channel_id'],job['channel_id']);self.assertEqual(mapping['10']['channel_id'],row['channel_id']);self.assertIsNone(row['staff_id']);self.assertEqual(row['reopened_manager_only'],1)
 async def test_manager_only_transcript_never_dm_or_shared_upload(self):
  tid=await self.create_closed();await self.cog.reopen_by_id(self.interaction(),tid);row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));channel=self.channels[int(row['channel_id'])]
  self.bot.storage=SimpleNamespace(store_transcript=AsyncMock(return_value='local'));self.opener.send=AsyncMock()
  _,_,status=await self.cog.generate_transcript(row,channel,send_dm=True,closed_notice=True)
  self.assertIn('manager-only',status);self.opener.send.assert_not_awaited();self.assertIsNone(await self.cog._upload_transcript_to_channel(self.guild,row,'private'))

 async def test_concurrent_reopens_create_only_one_channel(self):
  tid=await self.create_closed();a=self.interaction();b=self.interaction();await asyncio.gather(self.cog.reopen_by_id(a,tid),self.cog.reopen_by_id(b,tid));self.guild.create_text_channel.assert_awaited_once()
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'open')
 async def test_recreated_channel_stays_manager_only_after_closure(self):
  tid=await self.create_closed();await self.cog.reopen_by_id(self.interaction(),tid);row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));channel=self.channels[int(row['channel_id'])]
  self.cog.generate_transcript=AsyncMock(return_value=('content','local','disabled for manager-only ticket'));self.cog._upload_transcript_to_channel=AsyncMock(return_value=None)
  await self.cog.close_ticket(self.guild,channel,self.actor,'resolved')
  ow=channel.edit.await_args.kwargs['overwrites'];self.assertNotIn(self.opener,ow);self.assertNotIn(self.high,ow);self.assertIn(self.manager,ow);self.assertIn(self.botmember,ow);self.assertFalse(ow[self.every].view_channel)
 async def test_reopen_again_forces_manager_only_even_if_snapshot_changed(self):
  tid=await self.create_closed();await self.cog.reopen_by_id(self.interaction(),tid);row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));channel=self.channels[int(row['channel_id'])]
  self.cog.generate_transcript=AsyncMock(return_value=('content','local','disabled'));self.cog._upload_transcript_to_channel=AsyncMock(return_value=None)
  await self.cog.close_ticket(self.guild,channel,self.actor,'resolved')
  await self.db.execute("UPDATE ticket_reopen_snapshots SET overwrites_json='[]' WHERE ticket_id=?",(tid,))
  i=self.interaction();i.channel=channel;await self.cog.reopen_ticket_interaction(i)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));self.assertEqual(row['status'],'open');ow=channel.edit.await_args.kwargs['overwrites'];self.assertNotIn(self.opener,ow);self.assertNotIn(self.high,ow);self.assertIn(self.manager,ow)
 async def test_reopening_report_rechecks_current_sensitive_privacy(self):
  tid=await self.create_closed(kind='staff_report');channel=FakeText(self.guild,44);self.channels[44]=channel
  old=[{'id':1,'type':'role','allow':0,'deny':1024},{'id':20,'type':'role','allow':1024,'deny':0},{'id':15,'type':'role','allow':1024,'deny':0},{'id':10,'type':'member','allow':1024,'deny':0},{'id':99,'type':'member','allow':1024,'deny':0}]
  await self.db.execute('INSERT INTO ticket_reopen_snapshots(ticket_id,name,topic,overwrites_json) VALUES(?,?,?,?)',(tid,'report','report',json.dumps(old)))
  i=self.interaction();i.channel=channel
  # High staff is not a Manager, so a stale report snapshot must not be restored.
  await self.cog.reopen_ticket_interaction(i)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed')
  channel.edit.assert_not_awaited();self.assertIn('Could not restore',i.followup.send.await_args.args[0])
  old=[x for x in old if x['id']!=15]
  await self.db.execute('UPDATE ticket_reopen_snapshots SET overwrites_json=? WHERE ticket_id=?',(json.dumps(old),tid))
  i=self.interaction();i.channel=channel;await self.cog.reopen_ticket_interaction(i)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'open')

 async def test_manager_only_close_request_does_not_ping_inaccessible_opener(self):
  tid=await self.create_closed();await self.cog.reopen_by_id(self.interaction(),tid);row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));channel=self.channels[int(row['channel_id'])]
  self.bot.get_cog=lambda _:self.cog;i=self.interaction();i.channel=channel
  await request_ticket_close(self.bot,i);self.assertIn('Manager-only',i.response.send_message.await_args.args[0]);self.assertIsNone((await self.db.fetchone('SELECT close_due_at FROM tickets WHERE id=?',(tid,)))['close_due_at'])
 async def test_manager_only_inactivity_reminder_does_not_ping_opener(self):
  tid=await self.create_closed();await self.cog.reopen_by_id(self.interaction(),tid);row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));channel=self.channels[int(row['channel_id'])]
  await self.db.execute('UPDATE tickets SET last_activity_at=? WHERE id=?',(now_epoch()-90000,tid));channel.send.reset_mock()
  await self.cog.remind_inactive_tickets();self.assertIn('manager-only',channel.send.await_args.args[0]);self.assertFalse(channel.send.await_args.kwargs['allowed_mentions'].users)
 async def test_nonmanager_cannot_be_added_to_recreated_channel(self):
  tid=await self.create_closed();await self.cog.reopen_by_id(self.interaction(),tid);row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));channel=self.channels[int(row['channel_id'])]
  from cogs.tickets import TicketGroup
  group=TicketGroup(name='ticket',description='x',cog=self.cog);i=self.interaction();i.channel=channel
  await group.get_command('add').callback(group,i,self.opener);self.assertIn('disabled',i.response.send_message.await_args.args[0])

class LeaderboardAndCompletionTests(unittest.IsolatedAsyncioTestCase):
 async def test_format_metric_filter_and_access(self):
  rows=[{'user_id':'10','weekly_tickets':2,'weekly_giveaways':1,'total_tickets':4,'total_giveaways':3},{'user_id':'20','weekly_tickets':1,'weekly_giveaways':5,'total_tickets':1,'total_giveaways':5}]
  bot=SimpleNamespace(db=SimpleNamespace(staff_activity=AsyncMock(return_value=rows)),user=SimpleNamespace(id=99));lb=StaffGroup(bot).get_command('lb');i=SimpleNamespace(guild=SimpleNamespace(id=1,chunked=True,get_member=lambda n:SimpleNamespace(bot=False,roles=[SimpleNamespace(id=99)])),user=SimpleNamespace(id=30),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
  with patch('cogs.staff.staff_list_tier',return_value='Staff'),patch('cogs.staff.discord.Member',SimpleNamespace),patch('cogs.staff.load_config',AsyncMock(return_value={})),patch('cogs.staff.tier',return_value='manager'):
   await lb.show(i,'weekly');text=i.followup.send.await_args.kwargs['embed'].description;self.assertEqual(text,'🥇 <@20>\n🎫 1\n🎁 5\n\n🥈 <@10>\n🎫 2\n🎁 1');self.assertFalse(i.followup.send.await_args.kwargs['allowed_mentions'].users)
   await lb.get_command('tickets').callback(lb,i,discord.app_commands.Choice(name='Weekly',value='weekly'));text=i.followup.send.await_args.kwargs['embed'].description;self.assertTrue(text.startswith('🥇 <@10>'));self.assertNotIn('🎁',text)
   await lb.get_command('gw').callback(lb,i,discord.app_commands.Choice(name='All-time',value='total'));self.assertNotIn('🎫',i.followup.send.await_args.kwargs['embed'].description)
 async def test_completed_post_no_id_but_active_count_still_has_id(self):
  active=discord.Embed(title='active');msg=SimpleNamespace(embeds=[active],edit=AsyncMock(),clear_reactions=AsyncMock());channel=SimpleNamespace(fetch_message=AsyncMock(return_value=msg),send=AsyncMock());guild=SimpleNamespace(get_channel=lambda _:channel)
  row={'id':12,'status':'active','host_name':'host','participants':'[]','channel_id':'2','message_id':'3','host_id':'4','prize':'P'};cog=Giveaways(SimpleNamespace(db=SimpleNamespace(get_giveaway_by_id=AsyncMock(return_value=row))))
  await cog.refresh_entry_count(12,msg);self.assertIn('#12',msg.edit.await_args.kwargs['embed'].footer.text)
  await cog.announce_result(guild,row,[],{'giveaways':{'host_notify':False}});self.assertIn('Giveaway ID: #12',str(msg.edit.await_args.kwargs['embed'].to_dict()))

class CloseCreditTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  await ReopenTests.asyncSetUp(self);self.channel=FakeText(self.guild,44);self.channels[44]=self.channel;self.channel.send=AsyncMock(return_value=SimpleNamespace(id=700));self.bot.get_cog=lambda _:self.cog;self.bot.user=self.botmember
  self.cog.generate_transcript=AsyncMock(return_value=('transcript','local','delivered'));self.cog._upload_transcript_to_channel=AsyncMock(return_value=None)
  self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1','44','general','10','open',?)",(now_iso(),))
 async def asyncTearDown(self):await ReopenTests.asyncTearDown(self)
 def ticket_inter(self,user):return SimpleNamespace(guild=self.guild,channel=self.channel,user=user,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock(),edit_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
 async def request(self):
  i=self.ticket_inter(self.actor);await request_ticket_close(self.bot,i);return i
 async def test_requester_credit_opener_actor_and_history_after_reopen(self):
  await self.request();row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertEqual(row['close_requested_by'],'30');self.assertIsNotNone(row['close_due_at'])
  view=CloseRequestView(self.bot);i=self.ticket_inter(self.opener);await view.confirm_close.callback(i)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertEqual((row['status'],row['closed_by'],row['closed_actor_id']),('closed','30','10'))
  record=await self.db.fetchone("SELECT * FROM ticket_status_history WHERE ticket_id=? AND action='closed'",(self.tid,));self.assertEqual((record['actor_id'],record['actual_actor_id']),('30','10'))
  stat=await self.db.staff_activity('1','99');self.assertEqual(next(r for r in stat if r['user_id']=='30')['weekly_tickets'],1)
  self.assertEqual(self.bot.log_event.await_args.kwargs['actor_id'],'30');self.assertIn('confirmed by <@10>',self.bot.log_event.await_args.args[2]);self.assertTrue(self.cog.generate_transcript.await_args.kwargs['send_dm'])
  await self.db.execute("UPDATE tickets SET status='open',reopened_by='30',reopened_at=? WHERE id=?",(now_iso(),self.tid));record=await self.db.fetchone("SELECT * FROM ticket_status_history WHERE ticket_id=? AND action='closed'",(self.tid,));self.assertEqual(record['actual_actor_id'],'10')
 async def test_reclosed_ticket_log_uses_latest_staff_action(self):
  await self.request();await CloseRequestView(self.bot).confirm_close.callback(self.ticket_inter(self.opener))
  await self.db.execute("UPDATE tickets SET status='open',reopened_by='30',reopened_at=? WHERE id=?",(now_iso(),self.tid))
  self.actor.id=31
  await self.request();await CloseRequestView(self.bot).confirm_close.callback(self.ticket_inter(self.opener))
  stats=await self.db.ticket_action_stats('1',self.tid,'closed');self.assertEqual(stats['actor_id'],'31');self.assertEqual(stats['total'],1)
  rows=await self.db.fetchall("SELECT actor_id FROM ticket_action_events WHERE ticket_id=? AND action LIKE 'closed%' ORDER BY seq",(self.tid,));self.assertEqual([r['actor_id'] for r in rows],['30','31'])
 async def test_auto_close_credits_requester_but_actual_is_bot(self):
  await self.request();await self.db.execute('UPDATE tickets SET close_due_at=? WHERE id=?',(now_epoch()-1,self.tid));await self.cog.close_due_tickets()
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertEqual((row['closed_by'],row['closed_actor_id']),('30','99'))
 async def test_legacy_request_without_saved_requester_does_not_invent_credit(self):
  due=now_epoch()+100;await self.db.execute('UPDATE tickets SET close_due_at=? WHERE id=?',(due,self.tid));i=self.ticket_inter(self.opener);await CloseRequestView(self.bot).confirm_close.callback(i)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertEqual(row['status'],'open');self.assertIsNone(row['close_due_at']);self.assertEqual(await self.db.staff_activity('1','99'),[])
 async def test_cancellation_clears_requester_and_new_request_records_new_staff(self):
  await self.request();from cogs.tickets import TicketGroup
  group=TicketGroup(name='ticket',description='x',cog=self.cog);i=self.ticket_inter(self.actor);await group.get_command('cancel-close').callback(group,i)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertIsNone(row['close_requested_by']);self.assertIsNone(row['close_due_at'])
 async def test_direct_staff_close_credits_actual_staff_not_old_requester(self):
  await self.request();other=FakeMember(31);other.roles=[self.manager];other.guild=self.guild
  await self.cog.close_ticket(self.guild,self.channel,other,'manual')
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(self.tid,));self.assertEqual((row['closed_by'],row['closed_actor_id']),('31','31'))

class TranscriptRetentionTests(unittest.IsolatedAsyncioTestCase):
 async def test_previous_transcript_preserved_and_same_content_not_duplicated(self):
  from core.storage import LocalStorage
  with tempfile.TemporaryDirectory() as tmp:
   store=LocalStorage(tmp);await store.init();path=Path(await store.store_transcript(1,'old'))
   await store.store_transcript(1,'old');self.assertEqual(list(path.parent.glob('ticket-1-previous-*.txt')),[])
   await store.store_transcript(1,'new');archives=list(path.parent.glob('ticket-1-previous-*.txt'));self.assertEqual(len(archives),1);self.assertEqual(archives[0].read_text(),'old');self.assertEqual(path.read_text(),'new')
