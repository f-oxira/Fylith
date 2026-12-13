import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_iso
from core.storage import LocalStorage
from core.ticket_restore import parse_transcript, restore_history, validate_private_channel
from core.config_store import load_config, save_config
from cogs.tickets import Tickets, TicketGroup
from test_v2817_changes import FakeMember, FakeRole

TRANSCRIPT = '''=================================================
TRANSCRIPT - Ticket #1
Type: general
Created by: 10 (date)
Channel: old (44)
Generated: now
=================================================

[2026-11-01 12:34:56] Alice (10): Hello everyone
second line
    📎 Attachment: https://cdn.example/abc

[2026-11-01 12:35:00] Bob (11): thanks

=================================================
END OF TRANSCRIPT
================================================='''

class Channel:
 def __init__(self,guild):
  self.guild=guild;self.id=44;self.overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),guild.manager:discord.PermissionOverwrite(view_channel=True),guild.me:discord.PermissionOverwrite(view_channel=True)}
  self.messages=[];self.hooks=[];self.fail_lost=False
  self.send=AsyncMock();self.create_webhook=AsyncMock(side_effect=self.create_hook);self.webhooks=AsyncMock(side_effect=lambda:list(self.hooks))
 def permissions_for(self,target):
  if target is self.guild.default_role:return SimpleNamespace(view_channel=False)
  return SimpleNamespace(view_channel=True,manage_webhooks=True,read_message_history=True,send_messages=True,embed_links=True)
 async def history(self,**kwargs):
  for msg in self.messages:yield msg
 async def create_hook(self,*,name,reason):
  hook=SimpleNamespace(id=1000+len(self.messages),name=name,token='secret',user=self.guild.me)
  async def send(content,**kw):
   self.messages.append(SimpleNamespace(content=content,embeds=[kw['embed']],webhook_id=hook.id,kwargs=kw))
   if self.fail_lost:self.fail_lost=False;raise OSError('lost response')
   return self.messages[-1]
  async def delete(**kwargs):self.hooks.remove(hook)
  hook.send=AsyncMock(side_effect=send);hook.delete=AsyncMock(side_effect=delete);self.hooks.append(hook);return hook

class ParseTests(unittest.TestCase):
 def test_saved_messages_and_attachment_links(self):
  p=parse_transcript(TRANSCRIPT);self.assertEqual(len(p),2)
  self.assertEqual((p[0]['name'],p[0]['timestamp']),('Alice','2026-11-01 12:34:56'))
  self.assertIn('second line',p[0]['body']);self.assertIn('https://cdn.example/abc',p[0]['body']);self.assertEqual(p[1]['body'],'thanks')
 def test_long_body_split_and_unrecognised_text_preserved(self):
  p=parse_transcript('unknown raw ' + 'x'*2500)
  self.assertEqual(''.join(x['body'] for x in p),'unknown raw '+'x'*2500)
  self.assertTrue(all(len(x['body'])<=900 for x in p))

class RestoreTests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.temp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.temp.name)/'data.sqlite'));await self.db.init()
  self.storage=LocalStorage(self.temp.name);await self.storage.init()
  self.every=FakeRole(1);self.manager=FakeRole(20,3);self.botmember=FakeMember(99)
  self.guild=SimpleNamespace(id=1,owner_id=2,default_role=self.every,me=self.botmember,roles=[self.every,self.manager],manager=self.manager)
  self.guild.get_role=lambda n:{1:self.every,20:self.manager}.get(n);self.guild.get_member=lambda n:None
  self.channel=Channel(self.guild);self.guild.fetch_channel=AsyncMock(return_value=self.channel);self.guild.get_channel=lambda n:self.channel if n==44 else None
  self.bot=SimpleNamespace(db=self.db,storage=self.storage,log_event=AsyncMock());self.cog=Tickets(self.bot)
  self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,reopened_manager_only) VALUES('1','44','general','10','open',?,1)",(now_iso(),))
  cfg=await load_config(self.db,'1');cfg['roles']['manager_role_ids']=['20'];await save_config(self.db,'1',cfg)
  await self.storage.store_transcript(self.tid,TRANSCRIPT)
  self.patches=[patch('discord.TextChannel',Channel),patch('discord.Role',FakeRole),patch('discord.Member',FakeMember)]
  for p in self.patches:p.start()
 async def asyncTearDown(self):
  for p in reversed(self.patches):p.stop()
  await self.db.close();self.temp.cleanup()
 async def test_reposts_labeled_no_pings_once_and_removes_webhook(self):
  self.assertIn('restored',await restore_history(self.cog,self.guild,44,self.tid))
  self.assertEqual(len(self.channel.messages),2);self.assertEqual(self.channel.hooks,[])
  first=self.channel.messages[0];self.assertEqual(first.kwargs['username'],'Restored · Alice')
  self.assertFalse(first.kwargs['allowed_mentions'].users);self.assertFalse(first.kwargs['allowed_mentions'].everyone)
  self.assertIn('2026-11-01 12:34:56',first.embeds[0].description);self.assertIn('Attachment:',first.content)
  self.assertIn('already',await restore_history(self.cog,self.guild,44,self.tid));self.assertEqual(len(self.channel.messages),2)
 async def test_lost_send_is_adopted_from_marker_without_duplicate(self):
  self.channel.fail_lost=True
  with self.assertRaises(OSError):await restore_history(self.cog,self.guild,44,self.tid)
  self.assertEqual(len(self.channel.messages),1)
  self.assertIn('restored',await restore_history(self.cog,self.guild,44,self.tid))
  self.assertEqual(len(self.channel.messages),2);self.assertEqual(self.channel.messages[0].kwargs['username'],'Restored · Alice')
 async def test_uncertain_missing_message_never_blindly_retries(self):
  self.channel.fail_lost=True
  with self.assertRaises(OSError):await restore_history(self.cog,self.guild,44,self.tid)
  self.channel.messages.clear()
  with self.assertRaisesRegex(RuntimeError,'uncertain'):await restore_history(self.cog,self.guild,44,self.tid)
  self.assertEqual(len(self.channel.messages),0);self.channel.create_webhook.assert_awaited_once()
 async def test_changed_transcript_blocks_resume(self):
  self.channel.fail_lost=True
  with self.assertRaises(OSError):await restore_history(self.cog,self.guild,44,self.tid)
  await self.storage.store_transcript(self.tid,TRANSCRIPT+' changed')
  with self.assertRaisesRegex(RuntimeError,'changed'):await restore_history(self.cog,self.guild,44,self.tid)
  self.assertEqual(len(self.channel.messages),1)
 async def test_nonmanager_access_blocks_before_webhook(self):
  other=FakeRole(3);self.channel.overwrites[other]=discord.PermissionOverwrite(view_channel=True)
  with self.assertRaisesRegex(RuntimeError,'non-manager role'):await restore_history(self.cog,self.guild,44,self.tid)
  self.channel.create_webhook.assert_not_awaited();self.assertEqual(self.channel.messages,[])
 async def test_missing_manage_webhooks_blocks(self):
  self.channel.permissions_for=lambda target:SimpleNamespace(view_channel=target is not self.every,manage_webhooks=False,read_message_history=True)
  with self.assertRaisesRegex(RuntimeError,'Manage Webhooks'):await restore_history(self.cog,self.guild,44,self.tid)
  self.channel.create_webhook.assert_not_awaited()
 async def test_two_concurrent_runs_do_not_duplicate(self):
  await asyncio.gather(restore_history(self.cog,self.guild,44,self.tid),restore_history(self.cog,self.guild,44,self.tid))
  self.assertEqual(len(self.channel.messages),2);self.channel.create_webhook.assert_awaited_once()
 async def test_background_reports_missing_transcript(self):
  (Path(self.temp.name)/'transcripts'/f'ticket-{self.tid}.txt').unlink()
  await self.cog.start_history_restore(self.guild,44,self.tid)
  self.assertIn('No saved local transcript',self.channel.send.await_args.args[0]);self.channel.create_webhook.assert_not_awaited()
 async def test_manager_can_start_already_recreated_ticket(self):
  actor=FakeMember(30);actor.roles=[self.manager];actor.guild=self.guild
  interaction=SimpleNamespace(guild=self.guild,channel=self.channel,user=actor,response=SimpleNamespace(send_message=AsyncMock()))
  group=TicketGroup(name='ticket',description='x',cog=self.cog)
  with patch.object(self.cog,'start_history_restore') as start:
   await group.get_command('restore-history').callback(group,interaction)
  start.assert_called_once_with(self.guild,44,self.tid)
 async def test_manager_resolves_only_after_explicit_confirmation(self):
  self.channel.fail_lost=True
  with self.assertRaises(OSError):await restore_history(self.cog,self.guild,44,self.tid)
  self.channel.messages.clear();actor=FakeMember(30);actor.roles=[self.manager];actor.guild=self.guild
  i=SimpleNamespace(guild=self.guild,channel=self.channel,user=actor,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
  group=TicketGroup(name='ticket',description='x',cog=self.cog);cmd=group.get_command('resolve-restore');choice=discord.app_commands.Choice(name='retry',value='retry')
  await cmd.callback(group,i,choice,False)
  self.assertEqual((await self.db.fetchone('SELECT state FROM ticket_restore_jobs'))['state'],'pending')
  await cmd.callback(group,i,choice,True)
  self.assertEqual((await self.db.fetchone('SELECT state FROM ticket_restore_jobs'))['state'],'ready')
  await restore_history(self.cog,self.guild,44,self.tid);self.assertEqual(len(self.channel.messages),2)

 async def test_duplicate_background_requests_share_one_task(self):
  gate=asyncio.Event()
  async def held(*args):
   await gate.wait();return 'done'
  with patch('cogs.tickets.restore_history',side_effect=held) as worker:
   first=self.cog.start_history_restore(self.guild,44,self.tid)
   second=self.cog.start_history_restore(self.guild,44,self.tid)
   self.assertIs(first,second)
   gate.set();await first
  worker.assert_awaited_once()

 async def test_resolve_refuses_while_replay_is_running(self):
  gate=asyncio.Event()
  async def held(*args):
   await gate.wait();return 'done'
  actor=FakeMember(30);actor.roles=[self.manager];actor.guild=self.guild
  i=SimpleNamespace(guild=self.guild,channel=self.channel,user=actor,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
  group=TicketGroup(name='ticket',description='x',cog=self.cog)
  with patch('cogs.tickets.restore_history',side_effect=held):
   task=self.cog.start_history_restore(self.guild,44,self.tid)
   await group.get_command('resolve-restore').callback(group,i,discord.app_commands.Choice(name='retry',value='retry'),True)
   self.assertIn('still running',i.response.send_message.await_args.args[0])
   i.response.defer.assert_not_awaited();gate.set();await task

 async def test_changed_permissions_pause_before_next_message(self):
  original=self.channel.create_hook
  async def create(**kwargs):
   hook=await original(**kwargs);send=hook.send.side_effect
   async def change_after_first(*args,**kw):
    result=await send(*args,**kw)
    self.channel.overwrites[FakeRole(3)]=discord.PermissionOverwrite(view_channel=True)
    return result
   hook.send.side_effect=change_after_first
   return hook
  self.channel.create_webhook.side_effect=create
  with self.assertRaisesRegex(RuntimeError,'non-manager role'):await restore_history(self.cog,self.guild,44,self.tid)
  self.assertEqual(len(self.channel.messages),1);self.assertEqual(self.channel.hooks,[])

 async def test_reuses_webhook_when_create_response_was_lost(self):
  original=self.channel.create_hook
  async def lost_create(**kwargs):
   await original(**kwargs)
   raise OSError('lost create response')
  self.channel.create_webhook.side_effect=lost_create
  with self.assertRaises(OSError):await restore_history(self.cog,self.guild,44,self.tid)
  self.assertEqual(len(self.channel.hooks),1);self.assertEqual(len(self.channel.messages),0)
  self.channel.create_webhook.side_effect=original
  await restore_history(self.cog,self.guild,44,self.tid)
  self.channel.create_webhook.assert_awaited_once();self.assertEqual(len(self.channel.messages),2);self.assertEqual(self.channel.hooks,[])

 async def test_corrupt_progress_never_sends(self):
  import hashlib
  digest=hashlib.sha256(TRANSCRIPT.encode()).hexdigest()
  await self.db.execute("INSERT INTO ticket_restore_jobs(ticket_id,guild_id,channel_id,transcript_hash,nonce,next_part,state,updated_at) VALUES(?,?,?,?,?,-1,'ready',?)",(self.tid,'1','44',digest,'test',now_iso()))
  with self.assertRaisesRegex(RuntimeError,'progress is invalid'):await restore_history(self.cog,self.guild,44,self.tid)
  self.channel.create_webhook.assert_not_awaited()

 async def test_cleanup_failure_is_reported_and_retry_cleans_it(self):
  original=self.channel.create_hook
  async def create(**kwargs):
   hook=await original(**kwargs)
   hook.delete.side_effect=OSError('temporary cleanup error')
   return hook
  self.channel.create_webhook.side_effect=create
  result=await restore_history(self.cog,self.guild,44,self.tid)
  self.assertIn('could not be removed',result);self.assertEqual(len(self.channel.hooks),1)
  hook=self.channel.hooks[0]
  async def cleanup(**kw):self.channel.hooks.remove(hook)
  hook.delete.side_effect=cleanup
  self.assertIn('already',await restore_history(self.cog,self.guild,44,self.tid))
  self.assertEqual(self.channel.hooks,[]);self.assertEqual(len(self.channel.messages),2)


class AutoRestoreTests(__import__('test_v2817_changes').ReopenTests):
 async def test_new_replacement_schedules_transcript_restore(self):
  tid=await self.create_closed();self.bot.storage=SimpleNamespace(local_dir='data')
  with patch.object(self.cog,'start_history_restore') as start:
   await self.cog.reopen_by_id(self.interaction(),tid)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,))
  start.assert_called_once_with(self.guild,int(row['channel_id']),tid)
 async def test_existing_channel_does_not_repost_history(self):
  tid=await self.create_closed();channel=__import__('test_v2817_changes').FakeText(self.guild,44);self.channels[44]=channel
  self.bot.storage=SimpleNamespace(local_dir='data');self.cog.reopen_ticket_interaction=AsyncMock()
  with patch.object(self.cog,'start_history_restore') as start:
   await self.cog.reopen_by_id(self.interaction(),tid)
  start.assert_not_called()
