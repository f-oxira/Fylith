import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from test_v2817_changes import CloseCreditTests, ReopenTests
from cogs.tickets import Tickets, OpenTicketView, ClosedTicketView, LegacyTranscriptView
from cogs.staff import StaffGroup
from core.database import now_iso

class NewCloseTests(CloseCreditTests):
 async def test_staff_opener_cannot_direct_close_or_staff_button(self):
  self.opener.roles=[self.manager]
  i=self.ticket_inter(self.opener)
  with patch.object(self.cog,'close_ticket',new_callable=AsyncMock) as close:
   await Tickets.handle_close.callback(self.cog,i,None)
   self.assertIn('cannot close',i.response.send_message.await_args.args[0])
   i=self.ticket_inter(self.opener)
   await OpenTicketView(self.bot).close_ticket.callback(i)
   self.assertIn('cannot close',i.response.send_message.await_args.args[0])
   close.assert_not_awaited()
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(self.tid,)))['status'],'open')
 async def test_staffstats_matches_adjusted_leaderboard(self):
  self.bot.user=self.botmember;self.actor.display_name='Manager'
  await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES('1','test','30',10,1,?)",(now_iso(),))
  await self.db.execute("UPDATE tickets SET status='closed',closed_by='30' WHERE id=?",(self.tid,))
  await self.db.execute("INSERT INTO staff_adjustments(guild_id,user_id,tickets_total,giveaways_total,tickets_weekly,giveaways_weekly) VALUES('1','30',2,3,0,0)")
  i=self.ticket_inter(self.actor)
  await Tickets.staffstats.callback(self.cog,i,self.actor)
  emb=i.response.send_message.await_args.kwargs['embed']
  fields={f.name:int(f.value) for f in emb.fields}
  a=next(r for r in await self.db.staff_activity('1','99') if r['user_id']=='30')
  self.assertEqual(fields['Tickets closed'],a['total_tickets'])
  self.assertEqual(fields['Giveaways hosted'],a['total_giveaways'])
  self.assertEqual(fields['Combined total'],a['total_tickets']+a['total_giveaways'])

class RecreationDiagnosticTests(ReopenTests):
 async def test_failed_database_commit_recovers_existing_channel(self):
  tid=await self.create_closed();original=self.db.finish_ticket_recreation
  self.db.finish_ticket_recreation=AsyncMock(side_effect=OSError('example error'))
  i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.assertIn('saving the replacement to the database',i.followup.send.await_args.args[0])
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed')
  self.db.finish_ticket_recreation=original
  i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'open')
  self.guild.create_text_channel.assert_awaited_once()

class SmallTests(unittest.IsolatedAsyncioTestCase):
 async def test_legacy_transcript_button_is_noop(self):
  self.assertNotIn('ticket:send-transcript',[x.custom_id for x in ClosedTicketView(None).children])
  old=LegacyTranscriptView();i=SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
  await old.old_transcript.callback(i)
  self.assertIn('retired',i.response.send_message.await_args.args[0])
 async def test_leaderboard_four_ranks(self):
  rows=[{'user_id':str(x),'total_tickets':5-x,'total_giveaways':0} for x in range(1,5)]
  bot=SimpleNamespace(db=SimpleNamespace(staff_activity=AsyncMock(return_value=rows)),user=SimpleNamespace(id=99))
  group=StaffGroup(bot).get_command('lb')
  i=SimpleNamespace(guild=SimpleNamespace(id=1,chunked=True,get_member=lambda n:SimpleNamespace(bot=False)),user=SimpleNamespace(id=1),response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
  with patch('cogs.staff.staff_list_tier',return_value='Staff'),patch('cogs.staff.discord.Member',SimpleNamespace),patch('cogs.staff.load_config',AsyncMock(return_value={})),patch('cogs.staff.tier',return_value='manager'):
   await group.show(i,'total')
  text=i.followup.send.await_args.kwargs['embed'].description
  for badge in ['🥇','🥈','🥉','4.']:self.assertIn(badge,text)

class GiveawayRecoveryTests(unittest.IsolatedAsyncioTestCase):
 async def test_uncertain_job_is_throttled_and_never_blindly_recreated(self):
  from cogs.giveaways import Giveaways
  db=SimpleNamespace(get_giveaway_by_id=AsyncMock(return_value={'winner_tickets':'{}'}),reserve_winner_job=AsyncMock(return_value=False),fetchone=AsyncMock(return_value={'channel_id':None,'claim_snapshot':None}),register_winner_channel=AsyncMock())
  guild=SimpleNamespace(fetch_channels=AsyncMock(return_value=[]),create_text_channel=AsyncMock())
  cog=Giveaways(SimpleNamespace(db=db));gw={'id':1}
  with patch('cogs.giveaways.log.error') as error:
   await cog._create_winner_ticket_locked(guild,gw,'123',{})
   await cog._create_winner_ticket_locked(guild,gw,'123',{})
  error.assert_called_once();guild.fetch_channels.assert_awaited_once();guild.create_text_channel.assert_not_awaited();db.register_winner_channel.assert_not_awaited()

class LegacyMigrationTests(ReopenTests):
 async def test_bot_owned_closed_control_is_migrated(self):
  tid=await self.create_closed();channel=self.channels[44]=__import__('test_v2817_changes').FakeText(self.guild,44)
  item=lambda cid:SimpleNamespace(custom_id=cid)
  msg=SimpleNamespace(author=SimpleNamespace(id=99),components=[SimpleNamespace(children=[item('ticket:reopen'),item('ticket:delete'),item('ticket:send-transcript')])],edit=AsyncMock())
  other=SimpleNamespace(author=SimpleNamespace(id=10),components=msg.components,edit=AsyncMock())
  channel._messages=[msg,other];self.bot.user=self.botmember;self.bot.wait_until_ready=AsyncMock()
  with patch('cogs.tickets.asyncio.sleep',new_callable=AsyncMock):await self.cog._remove_old_unclaim_buttons()
  msg.edit.assert_awaited_once();other.edit.assert_not_awaited()
  self.assertNotIn('ticket:send-transcript',[c.custom_id for c in msg.edit.await_args.kwargs['view'].children])
