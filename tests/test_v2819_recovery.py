import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.channel_recovery import find_marked_channels
from cogs.giveaways import Giveaways
from test_v2817_changes import ReopenTests, FakeText, FakeCategory


class UnknownChannelReopenTests(ReopenTests):
 def make_unknown_listing(self):
  self.guild.fetch_channels.side_effect=discord.InvalidData('Unknown channel type 20')
  async def raw(_):
   return ([{'id':'900','type':20,'name':'server-hub'}] +
           [{'id':str(c.id),'type':0,'topic':c.topic} for c in self.channels.values() if isinstance(c,FakeText)] +
           [{'id':str(c.id),'type':4} for c in self.channels.values() if isinstance(c,FakeCategory)])
  self.guild._state=SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock(side_effect=raw)))

 async def test_unknown_type_does_not_block_recreation(self):
  self.make_unknown_listing();tid=await self.create_closed();i=self.interaction()
  await self.cog.reopen_by_id(i,tid)
  row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,))
  self.assertEqual(row['status'],'open');self.guild.create_text_channel.assert_awaited_once()
  created=self.channels[int(row['channel_id'])]
  self.assertTrue(created.overwrites[self.manager].view_channel)
  self.assertNotIn(self.opener,created.overwrites)
  self.guild._state.http.get_all_guild_channels.assert_awaited_once_with(self.guild.id)

 async def test_lost_response_unknown_type_recovers_same_channel(self):
  self.make_unknown_listing();tid=await self.create_closed();original=self.guild.create_text_channel.side_effect
  async def lost(**kw):
   await original(**kw)
   raise discord.HTTPException(SimpleNamespace(status=500,reason='error',headers={}), 'lost')
  self.guild.create_text_channel.side_effect=lost
  await self.cog.reopen_by_id(self.interaction(),tid)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed')
  self.guild.create_text_channel.side_effect=original
  await self.cog.reopen_by_id(self.interaction(),tid)
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'open')
  self.guild.create_text_channel.assert_awaited_once()

 async def test_incomplete_raw_listing_does_not_create(self):
  self.make_unknown_listing();tid=await self.create_closed()
  self.guild._state.http.get_all_guild_channels.return_value=[{'id':'900','type':20},{'id':'901','type':0}]
  self.guild._state.http.get_all_guild_channels.side_effect=None
  i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.guild.create_text_channel.assert_not_awaited()
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed')
  self.assertIn('not confirmed',i.followup.send.await_args.args[0])

 async def test_multiple_marked_channels_never_create(self):
  self.make_unknown_listing();tid=await self.create_closed();marker='ticket-reopen:test'
  from core.database import now_iso
  await self.db.execute("INSERT INTO ticket_recreate_jobs(ticket_id,guild_id,previous_channel_id,state,marker,updated_at) VALUES(?,?,?,'creating',?,?)",(tid,'1','44',marker,now_iso()))
  self.channels[601]=FakeText(self.guild,601,topic=marker);self.channels[602]=FakeText(self.guild,602,topic=marker)
  i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.assertIn('Multiple matching',i.followup.send.await_args.args[0])
  self.guild.create_text_channel.assert_not_awaited()
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed')

 async def test_raw_http_error_does_not_create(self):
  self.make_unknown_listing();tid=await self.create_closed()
  self.guild._state.http.get_all_guild_channels.side_effect=OSError('network error')
  i=self.interaction();await self.cog.reopen_by_id(i,tid)
  self.guild.create_text_channel.assert_not_awaited()
  self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'closed')


class RawMarkerTests(unittest.IsolatedAsyncioTestCase):
 async def test_unsupported_marker_and_malformed_listing_fail_closed(self):
  guild=SimpleNamespace(id=1,fetch_channels=AsyncMock(side_effect=discord.InvalidData('unknown')),
   fetch_channel=AsyncMock(),_state=SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock())))
  for payload in ([{'id':'1','type':20,'topic':'target'}], [{'id':'1'}], {'id':'1'}):
   guild._state.http.get_all_guild_channels.return_value=payload
   with self.assertRaises(discord.InvalidData):await find_marked_channels(guild,'target')
  guild.fetch_channel.assert_not_awaited()

 async def test_winner_fallback_recovers_unique_marker(self):
  marker='giveaway-winner:1:123';guild=SimpleNamespace(id=1,fetch_channels=AsyncMock(side_effect=discord.InvalidData('unknown')),
    _state=SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=[{'id':'90','type':20},{'id':'50','type':0,'topic':marker}]))))
  channel=FakeText(guild,50,topic=marker);channel.category_id=4;guild.fetch_channel=AsyncMock(return_value=channel)
  db=SimpleNamespace(get_giveaway_by_id=AsyncMock(return_value={'winner_tickets':'{}'}),reserve_winner_job=AsyncMock(return_value=False),fetchone=AsyncMock(return_value={'channel_id':None,'claim_snapshot':None}),register_winner_channel=AsyncMock())
  cog=Giveaways(SimpleNamespace(db=db))
  with patch('discord.TextChannel',FakeText):
   self.assertEqual(await cog._create_winner_ticket_locked(guild,{'id':1},'123',{}),'50')
  db.register_winner_channel.assert_awaited_once()

class ActualDiscordPyTests(unittest.IsolatedAsyncioTestCase):
 async def test_real_guild_parser_fallback_with_type_20(self):
  client=discord.Client(intents=discord.Intents.none())
  guild=discord.Guild(data={'id':'1','name':'example'},state=client._connection)
  text={'id':'50','guild_id':'1','type':0,'name':'ticket','position':0,'topic':'target','permission_overwrites':[]}
  payload=[{'id':'90','type':20,'name':'server-hub'},text]
  with patch.object(client.http,'get_all_guild_channels',new_callable=AsyncMock,return_value=payload),patch.object(client.http,'get_channel',new_callable=AsyncMock,return_value=text):
   with self.assertRaises(discord.InvalidData):await guild.fetch_channels()
   found=await find_marked_channels(guild,'target')
   self.assertEqual(len(found),1);self.assertIsInstance(found[0],discord.TextChannel);self.assertEqual(found[0].id,50)
  await client.close()
