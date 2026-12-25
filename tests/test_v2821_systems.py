import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
import cogs.private_strikes
from bot import Bot
from core.config_store import load_config, save_config
from core.database import Database, now_epoch
from core.management_checks import manager, can_target
from cogs.events import Events, EventGroup, EventView, parse_event_time
from cogs.strikes import Strikes, StrikeCommands, StrikeGroup, duration_seconds

class Role:
 def __init__(self,id,position=0,admin=False):self.id=id;self.position=position;self.permissions=SimpleNamespace(administrator=admin);self.mention=f'<@&{id}>';self.guild=None
 def __gt__(self,other):return (self.position,-self.id)>(other.position,-other.id)
 def is_default(self):return self.id==self.guild.id
class Member:
 def __init__(self,guild,id,roles=(),admin=False,bot=False):
  self.guild=guild;self.id=id;self.roles=list(roles);self.top_role=max(self.roles,key=lambda r:(r.position,-r.id)) if self.roles else guild.default_role
  self.guild_permissions=SimpleNamespace(administrator=admin);self.bot=bot;self.mention=f'<@{id}>';self.display_name=f'User {id}';self.send=AsyncMock()
class Message:
 def __init__(self,id,author,embed,view):self.id=id;self.author=author;self.embeds=[embed];self.view=view;self.edit=AsyncMock(side_effect=self._edit)
 async def _edit(self,**kw):
  self.embeds=[kw['embed']];self.view=kw['view']
class Channel:
 def __init__(self,guild,id,botmember):self.guild=guild;self.id=id;self.mention=f'<#{id}>';self.botmember=botmember;self.messages=[];self.send=AsyncMock(side_effect=self._send);self.fetch_message=AsyncMock(side_effect=self._fetch)
 def permissions_for(self,member):return SimpleNamespace(view_channel=True,send_messages=True,embed_links=True,read_message_history=True)
 async def _send(self,*args,**kw):
  msg=Message(self.id*10000+len(self.messages)+1,self.botmember,kw.get('embed'),kw.get('view'));self.messages.append(msg);return msg
 async def _fetch(self,id):return next(x for x in self.messages if x.id==id)
 async def history(self,**kw):
  for m in self.messages:yield m

class SystemsTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db.sqlite'));await self.db.init()
  self.every=Role(1);self.staff=Role(10,1);self.mgr=Role(20,3);self.upper=Role(30,4);self.special=Role(40,2)
  self.guild=SimpleNamespace(id=1,owner_id=2,roles=[self.every,self.staff,self.special,self.mgr,self.upper],default_role=self.every)
  for r in self.guild.roles:r.guild=self.guild
  self.guild.get_role=lambda n:next((r for r in self.guild.roles if r.id==n),None)
  self.botmember=Member(self.guild,99,[self.upper],bot=True);self.guild.me=self.botmember
  self.actor=Member(self.guild,3,[self.mgr]);self.target=Member(self.guild,4,[self.staff]);self.owner=Member(self.guild,2,[self.every]);self.player=Member(self.guild,5,[self.every])
  self.one=Channel(self.guild,111,self.botmember);self.two=Channel(self.guild,222,self.botmember);self.guild.get_channel=lambda n:{111:self.one,222:self.two}.get(n);self.guild.fetch_channel=AsyncMock(side_effect=lambda n:self.guild.get_channel(n))
  self.bot=SimpleNamespace(db=self.db,user=self.botmember,get_guild=lambda n:self.guild if n==1 else None)
  self.events=Events(self.bot);self.strikes=Strikes(self.bot);self.commands=StrikeCommands(self.bot)
  self.bot.get_cog=lambda n:{'Events':self.events,'Strikes':self.strikes}.get(n)
  cfg=await load_config(self.db,'1');cfg['roles']['staff_team_role_ids']=['10'];cfg['roles']['manager_role_ids']=['20'];await save_config(self.db,'1',cfg)
  self.patches=[patch('discord.Member',Member),patch('discord.Role',Role),patch('discord.TextChannel',Channel)]
  for p in self.patches:p.start()
 async def asyncTearDown(self):
  for p in reversed(self.patches):p.stop()
  await self.db.close();self.tmp.cleanup()
 def interaction(self,user=None,channel=None,message=None):
  return SimpleNamespace(guild=self.guild,user=user or self.actor,channel=channel or self.one,message=message,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
 async def create_event(self):
  return await self.db.execute("INSERT INTO managed_events(guild_id,title,description,prize,starts_at,status,creator_id,created_at) VALUES('1','Build event','Description','Prize',?,'upcoming','3',?)",(now_epoch()+3600,now_epoch()))
 async def test_event_join_leave_duplicate_end_and_winner(self):
  event=await self.create_event();self.assertIn('posted',await self.events.post(self.guild,self.one,event));self.assertIn('posted',await self.events.post(self.guild,self.two,event))
  view=EventView(self.bot);join=self.interaction(self.player,self.one,self.one.messages[0]);await view.join.callback(join)
  self.assertIn('joined',join.followup.send.await_args.args[0]);self.assertEqual(self.one.messages[0].embeds[0].fields[2].value,'1');self.assertEqual(self.two.messages[0].embeds[0].fields[2].value,'1')
  await view.join.callback(self.interaction(self.player,self.one,self.one.messages[0]));self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM managed_event_entries'))['n'],1)
  await view.leave.callback(self.interaction(self.player,self.one,self.one.messages[0]));self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM managed_event_entries'))['n'],0)
  await view.join.callback(self.interaction(self.player,self.one,self.one.messages[0]));group=EventGroup(self.bot);i=self.interaction()
  await group.get_command('end').callback(group,i,event,self.target)
  row=await self.db.fetchone('SELECT * FROM managed_events WHERE id=?',(event,));self.assertEqual((row['status'],row['winner_id']),('ended','4'))
  self.assertTrue(all(x.disabled for x in self.one.messages[0].view.children));self.assertIn('<@4>',str(self.one.messages[0].embeds[0].to_dict()))
  self.assertIn(self.target.mention,self.one.send.await_args_list[-1].args[0])
  i=self.interaction(self.owner,self.one,self.one.messages[0]);await view.join.callback(i);self.assertIn('ended',i.followup.send.await_args.args[0])
 async def test_member_event_list_is_private_and_scoped_to_their_registrations(self):
  upcoming=await self.create_event()
  active=await self.create_event();await self.db.execute("UPDATE managed_events SET status='active' WHERE id=?",(active,))
  ended=await self.create_event();await self.db.execute("UPDATE managed_events SET status='ended',winner_id='4' WHERE id=?",(ended,))
  other=await self.db.execute("INSERT INTO managed_events(guild_id,title,description,prize,starts_at,status,creator_id,created_at) VALUES('2','Other guild event','Description','Prize',?,'upcoming','3',?)",(now_epoch()+7200,now_epoch()))
  for event_id,guild_id,user_id in ((upcoming,'1','5'),(active,'1','5'),(ended,'1','5'),(other,'2','5'),(active,'1','6')):
   await self.db.execute('INSERT INTO managed_event_entries(event_id,guild_id,user_id,joined_at) VALUES(?,?,?,?)',(event_id,guild_id,user_id,now_epoch()))
  group=EventGroup(self.bot);interaction=self.interaction(self.player)
  await group.get_command('mine').callback(group,interaction)
  kwargs=interaction.response.send_message.await_args.kwargs
  self.assertTrue(kwargs['ephemeral']);self.assertFalse(kwargs['allowed_mentions'].users)
  description=kwargs['embed'].description
  self.assertIn(f'#{upcoming}',description);self.assertIn(f'#{active}',description)
  self.assertNotIn(f'#{ended}',description)
  self.assertEqual(description.count('Build event'),2)
 async def test_member_event_list_bounds_markdown_heavy_titles(self):
  for n in range(21):
   event=await self.db.execute("INSERT INTO managed_events(guild_id,title,description,prize,starts_at,status,creator_id,created_at) VALUES('1',?,'Description','Prize',?,'upcoming','3',?)",('*'*100,now_epoch()+n+1,now_epoch()))
   await self.db.execute('INSERT INTO managed_event_entries(event_id,guild_id,user_id,joined_at) VALUES(?,?,?,?)',(event,'1','5',now_epoch()))
  group=EventGroup(self.bot);interaction=self.interaction(self.player)
  await group.get_command('mine').callback(group,interaction)
  embed=interaction.response.send_message.await_args.kwargs['embed']
  self.assertLessEqual(len(embed.description),3900)
  self.assertIn('next 20',embed.footer.text)
 async def test_event_concurrent_join_is_unique_and_scoped(self):
  eid=await self.create_event();out=await asyncio.gather(*(self.events.change_entry(1,eid,5,True) for _ in range(20)))
  self.assertEqual(out.count('joined'),1);self.assertEqual(out.count('duplicate'),19)
  self.assertEqual(await self.events.change_entry(2,eid,6,True),'ended')
 async def test_event_uncertain_send_is_recovered_without_duplicate(self):
  eid=await self.create_event();under=self.one._send
  async def lost(*a,**kw):await under(*a,**kw);raise OSError('lost')
  self.one.send.side_effect=lost
  self.assertIn('not confirmed',await self.events.post(self.guild,self.one,eid))
  self.assertIn('recovered',await self.events.post(self.guild,self.one,eid));self.assertEqual(len(self.one.messages),1)
  await self.events.refresh(eid);self.assertEqual((await self.db.fetchone('SELECT state FROM managed_event_posts'))['state'],'posted')
 async def test_event_end_recovers_uncertain_post_then_disables(self):
  eid=await self.create_event();under=self.one._send
  async def lost(*a,**kw):await under(*a,**kw);raise OSError('lost')
  self.one.send.side_effect=lost;await self.events.post(self.guild,self.one,eid)
  group=EventGroup(self.bot);await group.get_command('end').callback(group,self.interaction(),eid,None)
  self.assertTrue(all(x.disabled for x in self.one.messages[0].view.children))
 async def test_event_permissions_and_time_validation(self):
  group=EventGroup(self.bot);i=self.interaction(self.player)
  await group.get_command('create').callback(group,i,'A','B','C','2030-01-01 12:00')
  self.assertIn('Manager+',i.response.send_message.await_args.args[0]);self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM managed_events'))['n'],0)
  with self.assertRaises(ValueError):parse_event_time('bad time')
  self.assertLess(parse_event_time('2000-01-01 00:00'),now_epoch())
  with self.assertRaises(ValueError):parse_event_time('1960-01-01 00:00')
 async def test_event_button_ids_are_persistent(self):
  v=EventView(self.bot);self.assertTrue(v.is_persistent());self.assertEqual({x.custom_id for x in v.children},{'event:join','event:leave'})
  await self.db.close();self.db=Database(str(Path(self.tmp.name)/'db.sqlite'));await self.db.init();self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM managed_events'))['n'],0)
 async def test_strike_default_three_preserves_existing_maximum(self):
  await self.db.execute("INSERT INTO strike_settings(guild_id,maximum) VALUES('2',5)")
  self.assertEqual((await self.strikes.settings(2))['maximum'],5)
  self.assertEqual((await self.strikes.settings(1))['maximum'],3)
  await self.strikes.issue(1,4,3,2,'first',60)
  await self.strikes.issue(1,4,3,1,'crossing',60)
  self.assertEqual([r['kind'] for r in await self.db.fetchall('SELECT kind FROM staff_strike_events ORDER BY id')],['issued','issued','maximum'])
 async def setup_strikes(self):
  await self.strikes.settings(1);await self.db.execute("UPDATE strike_settings SET log_channel_id='222',maximum=5 WHERE guild_id='1'")
 async def test_strike_self_view_is_private_and_scoped_to_the_member(self):
  await self.setup_strikes()
  await self.strikes.issue(1,4,3,2,'Another staff member secret',3600)
  await self.strikes.issue(1,5,3,1,'Own reason @everyone',3600)
  await self.strikes.issue(2,5,3,3,'Other server secret',3600)
  group=StrikeGroup(self.bot);i=self.interaction(self.player)
  await group.get_command('mine').callback(group,i)
  kwargs=i.response.send_message.await_args.kwargs;self.assertTrue(kwargs['ephemeral'])
  self.assertFalse(kwargs['allowed_mentions'].everyone)
  rendered=kwargs['embed'].description+'\n'+'\n'.join(field.value for field in kwargs['embed'].fields)
  self.assertIn('1/5',rendered);self.assertIn('Own reason',rendered)
  self.assertIn('@\u200beveryone',rendered)
  self.assertNotIn('Another staff member secret',rendered);self.assertNotIn('Other server secret',rendered)
 async def test_strikes_issue_remove_expire_history_and_crossing(self):
  await self.setup_strikes()
  first,total,_=await self.strikes.issue(1,4,3,3,'Reason one',60);self.assertEqual(total,3)
  second,total,_=await self.strikes.issue(1,4,3,2,'Reason two',60);self.assertEqual(total,5)
  kinds=[r['kind'] for r in await self.db.fetchall('SELECT kind FROM staff_strike_events ORDER BY id')];self.assertEqual(kinds,['issued','issued','maximum'])
  _,total,_=await self.strikes.remove(1,4,first['id'],3,'Reviewed');self.assertEqual(total,2)
  await self.db.execute('UPDATE staff_strikes SET expires_at=? WHERE id=?',(now_epoch()-1,second['id']));self.assertEqual(await self.strikes.expire_guild(1),1)
  states=[r['state'] for r in await self.db.fetchall('SELECT state FROM staff_strikes ORDER BY id')];self.assertEqual(states,['removed','expired'])
  kinds=[r['kind'] for r in await self.db.fetchall('SELECT kind FROM staff_strike_events ORDER BY id')];self.assertEqual(kinds,['issued','issued','maximum','removed','expired'])
  await self.strikes.flush(1);self.assertEqual(len(self.two.messages),5)
 async def test_auto_expiry_off_leaves_active_then_on_expires(self):
  await self.setup_strikes();row,_,_=await self.strikes.issue(1,4,3,1,'Reason',60)
  await self.db.execute("UPDATE strike_settings SET auto_expiry=0 WHERE guild_id='1'");await self.db.execute('UPDATE staff_strikes SET expires_at=? WHERE id=?',(now_epoch()-1,row['id']))
  self.assertEqual(await self.strikes.expire_guild(1),0);self.assertEqual((await self.db.fetchone('SELECT state FROM staff_strikes'))['state'],'active')
  await self.db.execute("UPDATE strike_settings SET auto_expiry=1 WHERE guild_id='1'");self.assertEqual(await self.strikes.expire_guild(1),1)
 async def test_concurrent_strikes_and_cross_server_isolation(self):
  await self.setup_strikes();out=await asyncio.gather(*(self.strikes.issue(1,4,3,1,'Reason',60) for _ in range(8)))
  self.assertEqual(sorted(x[1] for x in out),list(range(1,9)))
  self.assertEqual((await self.db.fetchone("SELECT COUNT(*) n FROM staff_strike_events WHERE kind='maximum'"))['n'],1)
  self.assertIsNone(await self.strikes.remove(2,4,out[0][0]['id'],3,'No'))
 async def test_invalid_input_and_hierarchy(self):
  await self.setup_strikes()
  self.assertFalse(can_target(self.actor,self.actor));self.assertFalse(can_target(self.actor,Member(self.guild,8,[self.upper])));self.assertTrue(can_target(self.actor,self.target));self.assertTrue(can_target(self.owner,self.actor))
  with self.assertRaises(ValueError):await self.strikes.issue(1,4,3,0,'Reason',60)
  with self.assertRaises(ValueError):await self.strikes.issue(1,4,3,1,' ',60)
  with self.assertRaises(ValueError):duration_seconds('-1d')
 async def test_direct_command_dm_failure_still_applies_and_logs(self):
  await self.setup_strikes();self.target.send.side_effect=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden',headers={}), 'no DMs')
  i=self.interaction();await self.commands.strike.callback(self.commands,i,self.target,2,'Reason','1d')
  self.assertEqual((await self.db.fetchone('SELECT SUM(amount) n FROM staff_strikes'))['n'],2)
  self.assertEqual(len(self.two.messages),1);self.assertIn('could not',i.followup.send.await_args_list[0].kwargs['content'])
  self.assertEqual(i.followup.send.await_args_list[0].kwargs['embed'].fields[3].value,'2/5')
 async def test_unauthorised_or_self_strike_refused(self):
  await self.setup_strikes();i=self.interaction(self.player)
  await self.commands.strike.callback(self.commands,i,self.target,1,'Reason','1d');self.assertIn('authorised',i.response.send_message.await_args.args[0])
  i=self.interaction();await self.commands.strike.callback(self.commands,i,self.actor,1,'Reason','1d');self.assertIn('yourself',i.response.send_message.await_args.args[0])
  self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM staff_strikes'))['n'],0)
 async def test_uncertain_log_send_is_not_blindly_duplicated(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,1,'Reason',60);under=self.two._send
  async def lost(*a,**kw):await under(*a,**kw);raise OSError('lost')
  self.two.send.side_effect=lost
  await self.strikes.flush(1);await self.strikes.flush(1)
  self.assertEqual(len(self.two.messages),1);self.assertEqual((await self.db.fetchone('SELECT delivery_state FROM staff_strike_events'))['delivery_state'],'sent')
 async def test_role_configuration_and_never_default(self):
  group=StrikeGroup(self.bot);i=self.interaction();choice=discord.app_commands.Choice(name='add',value='add_manager')
  await group.get_command('config').callback(group,i,default_expiry='never',role=self.special,role_action=choice)
  s=await self.strikes.settings(1);self.assertIsNone(s['default_duration']);self.assertEqual(json.loads(s['manager_roles']),['40'])
  special=Member(self.guild,7,[self.special]);self.assertTrue(await self.strikes.authorised(special));self.assertFalse(await self.strikes.authorised(special,config=True))
 async def test_event_create_slash_and_list_players(self):
  group=EventGroup(self.bot);i=self.interaction()
  await group.get_command('create').callback(group,i,'Minecraft build','Build together','Diamonds','2099-01-02 19:30')
  self.assertEqual(len(self.one.messages),1)
  row=await self.db.fetchone('SELECT * FROM managed_events');self.assertEqual(row['title'],'Minecraft build')
  self.assertEqual(len(self.one.messages[0].view.children),2)
  await self.events.change_entry(1,row['id'],self.player.id,True)
  q=self.interaction();await group.get_command('players').callback(group,q,row['id'],1)
  self.assertIn('1 total',q.response.send_message.await_args.kwargs['embed'].footer.text)
  q=self.interaction(self.player);await group.get_command('players').callback(group,q,row['id'],1)
  self.assertIn('Manager+',q.response.send_message.await_args.args[0])
  q=self.interaction(self.player);await group.get_command('list').callback(group,q,1)
  self.assertIn('Minecraft build',q.response.send_message.await_args.kwargs['embed'].description)

 async def test_event_start_advancement_and_persistence(self):
  eid=await self.create_event();await self.events.post(self.guild,self.one,eid)
  await self.db.execute('UPDATE managed_events SET starts_at=? WHERE id=?',(now_epoch()-1,eid))
  await self.events.advance();await self.events.refresh(eid)
  self.assertEqual((await self.db.fetchone('SELECT status FROM managed_events'))['status'],'active')
  self.assertEqual(self.one.messages[0].embeds[0].fields[3].value,'Active')
  await self.events.change_entry(1,eid,5,True)
  await self.db.close();self.db=Database(str(Path(self.tmp.name)/'db.sqlite'));await self.db.init()
  self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM managed_event_entries'))['n'],1)
  self.assertEqual((await self.db.fetchone("SELECT COUNT(*) n FROM managed_event_posts WHERE state='posted'"))['n'],1)

 async def test_refresh_does_not_clear_newer_update(self):
  eid=await self.create_event();await self.events.post(self.guild,self.one,eid)
  await self.db.execute('UPDATE managed_event_posts SET dirty=1')
  started=asyncio.Event();release=asyncio.Event();original=self.one.messages[0]._edit
  async def delayed(**kw):started.set();await release.wait();await original(**kw)
  self.one.messages[0].edit.side_effect=delayed
  task=asyncio.create_task(self.events.refresh(eid));await started.wait()
  await self.db.execute('UPDATE managed_events SET starts_at=? WHERE id=?',(now_epoch()-1,eid));await self.events.advance()
  release.set();await task
  self.assertEqual((await self.db.fetchone('SELECT dirty FROM managed_event_posts'))['dirty'],1)

 async def test_unknown_event_post_is_never_resent(self):
  eid=await self.create_event();self.one.send.side_effect=OSError('unknown')
  await self.events.post(self.guild,self.one,eid);await self.events.post(self.guild,self.one,eid)
  self.one.send.assert_awaited_once();self.assertEqual((await self.db.fetchone('SELECT state FROM managed_event_posts'))['state'],'posting')

 async def test_no_strikes_without_accessible_log_channel(self):
  await self.strikes.settings(1);i=self.interaction()
  await self.commands.strike.callback(self.commands,i,self.target,1,'Reason','1d')
  self.assertIn('log channel',i.response.send_message.await_args.args[0]);self.assertEqual((await self.db.fetchone('SELECT COUNT(*) n FROM staff_strikes'))['n'],0)

 async def test_removal_roles_can_view_but_cannot_issue_or_configure(self):
  await self.setup_strikes();await self.db.execute("UPDATE strike_settings SET remove_roles='[\"40\"]' WHERE guild_id='1'")
  remover=Member(self.guild,7,[self.special]);self.assertFalse(await self.strikes.authorised(remover));self.assertTrue(await self.strikes.authorised(remover,remove=True));self.assertFalse(await self.strikes.authorised(remover,config=True))
  i=self.interaction(remover);await self.commands.strikelist.callback(self.commands,i,1)
  self.assertIsNotNone(i.response.send_message.await_args.kwargs['embed'])

 async def test_lower_maximum_creates_escalation(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,3,'Reason',60)
  group=StrikeGroup(self.bot);await group.get_command('config').callback(group,self.interaction(),maximum=3)
  self.assertEqual((await self.db.fetchone("SELECT COUNT(*) n FROM staff_strike_events WHERE kind='maximum'"))['n'],1)
  await self.strikes.flush(1);self.assertEqual(len(self.two.messages),2)

 async def test_log_uncertainty_without_match_remains_for_review(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,1,'Reason',60)
  self.two.send.side_effect=OSError('unknown');await self.strikes.flush(1);await self.strikes.flush(1)
  self.two.send.assert_awaited_once();self.assertEqual((await self.db.fetchone('SELECT delivery_state FROM staff_strike_events'))['delivery_state'],'uncertain')

 async def test_never_expiry_and_lifecycle_survives_restart(self):
  await self.setup_strikes();row,total,_=await self.strikes.issue(1,4,3,1,'Permanent',None)
  self.assertIsNone(row['expires_at']);await self.db.close();self.db=Database(str(Path(self.tmp.name)/'db.sqlite'));await self.db.init()
  self.assertEqual((await self.db.fetchone('SELECT state FROM staff_strikes WHERE id=?',(row['id'],)))['state'],'active')
  self.assertEqual((await self.db.fetchone('SELECT reason FROM staff_strikes WHERE id=?',(row['id'],)))['reason'],'Permanent')

 async def test_running_bot_registers_all_commands(self):
  from core.storage import LocalStorage
  for p in reversed(self.patches):p.stop()
  bot=Bot();bot.db=Database(str(Path(self.tmp.name)/'startup.sqlite'));bot.storage=LocalStorage(self.tmp.name);bot.tree.sync=AsyncMock(return_value=[])
  try:
   await bot._async_setup_hook();await bot.setup_hook()
   tree={c.name:c for c in bot.tree.get_commands()}
   for name in ('event','strike','strikes','strikelist'):self.assertIn(name,tree)
   for command in tree.values():command.to_dict(bot.tree)
  finally:
   await bot.close()
   for p in self.patches:p.start()

 async def test_disabled_dms_and_custom_announcement(self):
  await self.setup_strikes();await self.db.execute("UPDATE strike_settings SET dm_enabled=0,announce_channel_id='222' WHERE guild_id='1'")
  i=self.interaction();await self.commands.strike.callback(self.commands,i,self.target,1,'Reason','never')
  self.target.send.assert_not_awaited();self.assertEqual(len(self.two.messages),2)
  self.assertEqual((await self.db.fetchone('SELECT expires_at FROM staff_strikes'))['expires_at'],None)

 async def test_escalation_notifies_only_configured_manager_role(self):
  await self.setup_strikes();await self.db.execute("UPDATE strike_settings SET maximum_alert_role_id='20' WHERE guild_id='1'")
  await self.strikes.issue(1,4,3,5,'Reason',60);await self.strikes.flush(1)
  escalation=self.two.messages[-1];self.assertIn('maximum',escalation.embeds[0].title.lower())
  sent=self.two.send.await_args_list[-1].kwargs
  self.assertIn(self.mgr.mention,sent['content']);self.assertFalse(sent['allowed_mentions'].users)
  self.assertEqual([r.id for r in sent['allowed_mentions'].roles],[20])
  self.assertEqual(self.target.roles,[self.staff])

 async def test_escalation_without_role_has_no_mention(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,5,'Reason',60);await self.strikes.flush(1)
  sent=self.two.send.await_args_list[-1].kwargs
  self.assertEqual(sent['content'],'Management attention required.')
  self.assertFalse(sent['allowed_mentions'].users);self.assertFalse(sent['allowed_mentions'].roles)

 async def test_alert_role_config_validates_and_audits(self):
  group=StrikeGroup(self.bot);i=self.interaction()
  await group.get_command('alert-role').callback(group,i,self.staff,False)
  self.assertIn('configured Manager',i.response.send_message.await_args.args[0])
  i=self.interaction();await group.get_command('alert-role').callback(group,i,self.mgr,False)
  self.assertEqual((await self.db.fetchone('SELECT maximum_alert_role_id FROM strike_settings'))['maximum_alert_role_id'],'20')
  audit=await self.db.fetchone('SELECT * FROM strike_alert_role_audit');self.assertEqual((audit['actor_id'],audit['new_role_id']),('3','20'))
  i=self.interaction();await group.get_command('alert-role').callback(group,i,None,True)
  self.assertIsNone((await self.db.fetchone('SELECT maximum_alert_role_id FROM strike_settings'))['maximum_alert_role_id'])

 async def test_removed_record_logs_removal_reason(self):
  await self.setup_strikes();row,_,_=await self.strikes.issue(1,4,3,1,'Original reason',60)
  group=StrikeGroup(self.bot);i=self.interaction()
  await group.get_command('remove').callback(group,i,self.target,row['id'],'Appeal accepted')
  event=await self.db.fetchone("SELECT * FROM staff_strike_events WHERE kind='removed'")
  self.assertEqual(event['removal_reason'],'Appeal accepted');self.assertEqual(event['reason'],'Original reason')
  history=await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?',(row['id'],))
  self.assertEqual((history['state'],history['removed_by']),('removed','3'))

 async def test_operator_status_is_not_a_manager_grant(self):
  with patch.dict('os.environ',{'BOT_OPERATOR_IDS':str(self.player.id)}):
   self.assertFalse(manager(self.player,await load_config(self.db,'1')))
   self.assertFalse(await self.strikes.authorised(self.player))

 async def test_long_history_embeds_keep_full_reasons(self):
  await self.setup_strikes();reason='x'*900;row,_,_=await self.strikes.issue(1,4,3,1,reason,60)
  await self.strikes.remove(1,4,row['id'],3,'z'*900)
  group=StrikeGroup(self.bot);i=self.interaction()
  await group.get_command('info').callback(group,i,self.target,1)
  emb=i.response.send_message.await_args.kwargs['embed']
  self.assertLessEqual(len(emb),6000)
  self.assertEqual(next(x.value for x in emb.fields if x.name=='Reason'),reason)
  self.assertEqual(next(x.value for x in emb.fields if x.name=='Removal reason'),'z'*900)

 async def test_everyone_role_does_not_authorise_managers_or_staff(self):
  from core.management_checks import target_is_staff
  cfg=await load_config(self.db,'1');cfg['roles']['manager_role_ids']=['1'];cfg['roles']['high_staff_role_ids']=['1'];cfg['roles']['staff_team_role_ids']=['1']
  self.player.roles=[self.every]
  self.assertFalse(manager(self.player,cfg));self.assertFalse(target_is_staff(self.player,cfg))

 async def test_event_explicit_confirmation_can_retry_absent_post(self):
  eid=await self.create_event();self.one.send.side_effect=OSError('unknown')
  await self.events.post(self.guild,self.one,eid)
  self.one.send.side_effect=self.one._send
  result=await self.events.post(self.guild,self.one,eid,confirm_absent=True)
  self.assertIn('posted',result);self.assertEqual(len(self.one.messages),1)

 async def test_log_explicit_confirmation_can_retry_absent_record(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,1,'Reason',60)
  self.two.send.side_effect=OSError('unknown');await self.strikes.flush(1)
  row=await self.db.fetchone('SELECT * FROM staff_strike_events')
  self.assertIn('confirm_log_missing',await self.strikes.resolve_log(self.guild,row['id'],False))
  self.two.send.side_effect=self.two._send
  self.assertIn('queued',await self.strikes.resolve_log(self.guild,row['id'],True))
  await self.strikes.flush(1);self.assertEqual(len(self.two.messages),1)
  self.assertEqual((await self.db.fetchone('SELECT delivery_state FROM staff_strike_events'))['delivery_state'],'sent')

 async def test_forbidden_log_is_queued_and_retried(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,1,'Reason',60)
  self.two.send.side_effect=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden',headers={}), 'blocked')
  await self.strikes.flush(1)
  self.assertEqual((await self.db.fetchone('SELECT delivery_state FROM staff_strike_events'))['delivery_state'],'pending')
  await self.db.execute('UPDATE staff_strike_events SET next_attempt=0')
  self.two.send.side_effect=self.two._send;await self.strikes.flush(1)
  self.assertEqual((await self.db.fetchone('SELECT delivery_state FROM staff_strike_events'))['delivery_state'],'sent')

 async def test_event_failed_edit_remains_queued(self):
  eid=await self.create_event();await self.events.post(self.guild,self.one,eid)
  await self.events.change_entry(1,eid,5,True)
  self.one.messages[0].edit.side_effect=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden',headers={}), 'blocked')
  await self.events.refresh(eid);self.assertEqual((await self.db.fetchone('SELECT dirty FROM managed_event_posts'))['dirty'],1)
  self.one.messages[0].edit.side_effect=self.one.messages[0]._edit
  await self.events.refresh(eid);self.assertEqual((await self.db.fetchone('SELECT dirty FROM managed_event_posts'))['dirty'],0)

 async def test_event_create_in_past_is_active(self):
  group=EventGroup(self.bot);i=self.interaction()
  await group.get_command('create').callback(group,i,'Now','Started already','Prize','2000-01-01 00:00')
  self.assertEqual((await self.db.fetchone('SELECT status FROM managed_events'))['status'],'active')

 async def test_winner_announcement_failure_preserves_end(self):
  eid=await self.create_event();await self.events.post(self.guild,self.one,eid)
  self.one.send.side_effect=OSError('uncertain response')
  i=self.interaction();await EventGroup(self.bot).get_command('end').callback(EventGroup(self.bot),i,eid,self.target)
  self.assertEqual((await self.db.fetchone('SELECT status FROM managed_events WHERE id=?',(eid,)))['status'],'ended')
  self.assertIn('could not be confirmed',i.followup.send.await_args.args[0])

 async def test_pending_strike_logs_follow_new_log_channel(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,1,'Reason',60)
  group=StrikeGroup(self.bot);await group.get_command('config').callback(group,self.interaction(),log_channel=self.one)
  record=await self.db.fetchone('SELECT * FROM staff_strike_events')
  self.assertEqual(record['log_channel_id'],'111')
  await self.strikes.flush(1);self.assertEqual(len(self.one.messages),1)

 async def test_absent_history_permission_cannot_confirm_event_absence(self):
  eid=await self.create_event();self.one.send.side_effect=OSError('unknown')
  await self.events.post(self.guild,self.one,eid)
  self.one.permissions_for=lambda member:SimpleNamespace(view_channel=True,read_message_history=False)
  self.one.send.side_effect=self.one._send
  result=await self.events.post(self.guild,self.one,eid,confirm_absent=True)
  self.assertIn('could not check',result);self.one.send.assert_awaited_once()

 async def test_absent_history_permission_cannot_confirm_log_absence(self):
  await self.setup_strikes();await self.strikes.issue(1,4,3,1,'Reason',60)
  self.two.send.side_effect=OSError('unknown');await self.strikes.flush(1)
  row=await self.db.fetchone('SELECT * FROM staff_strike_events')
  self.two.permissions_for=lambda member:SimpleNamespace(view_channel=True,read_message_history=False)
  self.assertIn('Could not safely',await self.strikes.resolve_log(self.guild,row['id'],True))
  self.assertEqual((await self.db.fetchone('SELECT delivery_state FROM staff_strike_events'))['delivery_state'],'uncertain')

 async def test_strike_history_can_show_departed_user(self):
  await self.setup_strikes();await self.strikes.issue(1,77,3,1,'Past record',60)
  departed=SimpleNamespace(id=77,display_name='Former staff');group=StrikeGroup(self.bot);i=self.interaction()
  await group.get_command('info').callback(group,i,departed,1)
  embed=i.response.send_message.await_args.kwargs['embed']
  self.assertIn('Former staff',embed.title)
  self.assertIn('Past record',str(embed.to_dict()))

 async def test_partial_removal_keeps_original_and_records_every_action(self):
  await self.setup_strikes();row,total,_=await self.strikes.issue(1,4,3,3,'Issued together',60)
  _,total,_=await self.strikes.remove(1,4,row['id'],3,'First appeal',1)
  self.assertEqual(total,2)
  case=await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?',(row['id'],))
  self.assertEqual((case['amount'],case['remaining'],case['state']),(3,2,'active'))
  with self.assertRaises(ValueError):await self.strikes.remove(1,4,row['id'],3,'Too many',3)
  _,total,_=await self.strikes.remove(1,4,row['id'],3,'Second appeal',1)
  self.assertEqual(total,1)
  records=await self.db.fetchall('SELECT * FROM staff_strike_removals ORDER BY id')
  self.assertEqual([r['amount'] for r in records],[1,1]);self.assertEqual([r['reason'] for r in records],['First appeal','Second appeal'])
  logs=await self.db.fetchall("SELECT amount FROM staff_strike_events WHERE kind='removed' ORDER BY id")
  self.assertEqual([r['amount'] for r in logs],[1,1])
  await self.db.execute('UPDATE staff_strikes SET expires_at=? WHERE id=?',(now_epoch()-1,row['id']))
  await self.strikes.expire_guild(1)
  case=await self.db.fetchone('SELECT * FROM staff_strikes WHERE id=?',(row['id'],))
  self.assertEqual((case['amount'],case['remaining'],case['state']),(3,0,'expired'))
  self.assertEqual((await self.db.fetchone("SELECT amount FROM staff_strike_events WHERE kind='expired'"))['amount'],1)

 async def test_partial_removal_slash_option(self):
  await self.setup_strikes();row,_,_=await self.strikes.issue(1,4,3,3,'Reason',60)
  group=StrikeGroup(self.bot);i=self.interaction()
  await group.get_command('remove').callback(group,i,self.target,row['id'],'Reviewed',1)
  self.assertIn('1 point',i.followup.send.await_args.args[0]);self.assertIn('2/5',i.followup.send.await_args.args[0])

 async def test_group_payloads(self):
  event=EventGroup(self.bot);strikes=StrikeGroup(self.bot)
  self.assertEqual({x.name for x in event.commands},{'create','announce','list','mine','players','end'})
  self.assertEqual({x.name for x in strikes.commands},{'remove','info','config','alert-role','mine'})
  client=discord.Client(intents=discord.Intents.none());tree=discord.app_commands.CommandTree(client)
  for cmd in (event,strikes):cmd.to_dict(tree)
  await client.close()
