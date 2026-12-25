import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.announcements import AnnounceGroup
from cogs.ticket_categories import TicketCategoriesGroup
from cogs.tickets import request_ticket_close, CloseRequestView
from core.database import now_epoch
import test_v2817_changes as fixtures
FakeMember, FakeText = fixtures.FakeMember, fixtures.FakeText


class CloseRequestSafetyTests(fixtures.CloseCreditTests):
    async def test_opener_cannot_request_even_with_staff_role(self):
        self.opener.roles = [self.manager]
        interaction = self.ticket_inter(self.opener)
        await request_ticket_close(self.bot, interaction)
        self.assertIn('opener cannot request', interaction.response.send_message.await_args.args[0])
        self.channel.send.assert_not_awaited()
        row = await self.db.fetchone('SELECT * FROM tickets WHERE id=?', (self.tid,))
        self.assertIsNone(row['close_due_at'])

    async def test_self_request_is_cancelled_when_opener_confirms(self):
        due = now_epoch() + 100
        await self.db.execute('UPDATE tickets SET close_due_at=?, close_requested_by=? WHERE id=?', (due, '10', self.tid))
        interaction = self.ticket_inter(self.opener)
        await CloseRequestView(self.bot).confirm_close.callback(interaction)
        row = await self.db.fetchone('SELECT * FROM tickets WHERE id=?', (self.tid,))
        self.assertEqual(row['status'], 'open')
        self.assertIsNone(row['close_due_at'])
        self.assertIn('cancelled', interaction.followup.send.await_args.args[0])
        self.cog.generate_transcript.assert_not_awaited()

    async def test_worker_cancels_future_and_expired_self_requests(self):
        future = now_epoch() + 100
        await self.db.execute('UPDATE tickets SET close_due_at=?, close_requested_by=? WHERE id=?', (future, '10', self.tid))
        other = await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,close_due_at,close_requested_by) VALUES('1','45','general','11','open','x',?,'11')", (now_epoch()-1,))
        await self.cog.close_due_tickets()
        for tid in (self.tid, other):
            row = await self.db.fetchone('SELECT * FROM tickets WHERE id=?', (tid,))
            self.assertEqual(row['status'], 'open')
            self.assertIsNone(row['close_due_at'])
            self.assertIsNone(row['close_requested_by'])

    async def test_closing_a_test_ticket_does_not_log_or_send_transcript(self):
        test_channel=FakeText(self.guild,45)
        self.channels[45]=test_channel
        tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,is_test) VALUES('1','45','general','10','open','2020-01-01 00:00:00 UTC',1)")
        await self.cog.close_ticket(self.guild,test_channel,self.actor,'test')
        row=await self.db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,))
        self.assertEqual(row['status'],'closed')
        self.assertIsNone(row['transcript_channel_id'])
        self.cog.generate_transcript.assert_not_awaited()
        self.cog._upload_transcript_to_channel.assert_not_awaited()
        self.bot.log_event.assert_not_awaited()
        self.assertEqual(await self.db.fetchall('SELECT * FROM ticket_action_events WHERE ticket_id=?',(tid,)),[])
        self.assertIn('test-',test_channel.edit.await_args.kwargs['name'])

    async def test_legacy_self_request_is_not_restored(self):
        await self.db.execute('UPDATE tickets SET close_due_at=?, close_requested_by=? WHERE id=?', (now_epoch()+100, '10', self.tid))
        self.assertEqual(await self.cog.restore_close_request_buttons(), 0)
        self.channel.send.assert_not_awaited()
        self.assertIsNone((await self.db.fetchone('SELECT * FROM tickets WHERE id=?', (self.tid,)))['close_due_at'])


class PermissionAndAnnouncementsTests(unittest.IsolatedAsyncioTestCase):
    async def test_plain_announcement_mentions_are_disabled(self):
        guild = SimpleNamespace(id=1, me=object())
        channel = FakeText(guild, 2)
        channel.permissions_for = lambda who: SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
        actor = FakeMember(4)
        inter = SimpleNamespace(guild=guild, user=actor, channel=channel, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        group = AnnounceGroup(SimpleNamespace(db=object()))
        with patch('cogs.announcements.discord.Member', FakeMember), patch('cogs.announcements.discord.TextChannel', FakeText), patch('cogs.announcements.load_config', AsyncMock(return_value={})), patch('cogs.announcements.manager', return_value=True):
            await group.post(inter, channel, text='@everyone <@123>')
        allowed = channel.send.await_args.kwargs['allowed_mentions']
        self.assertFalse(allowed.everyone)
        self.assertFalse(allowed.users)
        self.assertFalse(allowed.roles)

    async def test_manager_can_opt_in_to_pings_when_bot_has_permission(self):
        role = SimpleNamespace(id=123, mentionable=True, is_default=lambda: False)
        guild = SimpleNamespace(id=1, me=object(), get_role=lambda role_id: role if role_id == 123 else None)
        channel = FakeText(guild, 2)
        channel.permissions_for = lambda who: SimpleNamespace(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            mention_everyone=(who is guild.me),
        )
        actor = FakeMember(4)
        inter = SimpleNamespace(
            guild=guild,
            user=actor,
            channel=channel,
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        group = AnnounceGroup(SimpleNamespace(db=object()))
        content = '@everyone @here <@&123> <@456>'
        with patch('cogs.announcements.discord.Member', FakeMember), patch('cogs.announcements.discord.TextChannel', FakeText), patch('cogs.announcements.load_config', AsyncMock(return_value={})), patch('cogs.announcements.manager', return_value=True):
            await group.post(inter, channel, text=content, mentions=True)
        sent = channel.send.await_args.kwargs
        self.assertEqual(sent['content'], content)
        self.assertEqual(sent['allowed_mentions'].to_dict()['parse'], ['everyone', 'users', 'roles'])
        self.assertIn('Mentions were enabled', inter.followup.send.await_args.args[0])

    async def test_non_manager_cannot_announce(self):
        guild = SimpleNamespace(id=1)
        inter = SimpleNamespace(guild=guild, user=FakeMember(4), response=SimpleNamespace(send_message=AsyncMock()))
        group = AnnounceGroup(SimpleNamespace(db=object()))
        with patch('cogs.announcements.discord.Member', FakeMember), patch('cogs.announcements.load_config', AsyncMock(return_value={})), patch('cogs.announcements.manager', return_value=False):
            await group.post(inter, None, text='hello')
        self.assertIn('Only Manager+', inter.response.send_message.await_args.args[0])

    async def test_staff_can_move_registered_but_not_bypass(self):
        guild=SimpleNamespace(id=1)
        channel=SimpleNamespace(id=42,edit=AsyncMock())
        ticket={'id':7,'status':'open','ticket_type':'general'}
        cog=SimpleNamespace(_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)),
                            _get_ticket_from_channel=AsyncMock(return_value=ticket),_close_locks={})
        db=SimpleNamespace(execute=AsyncMock(),fetchone=AsyncMock(return_value=None))
        group=TicketCategoriesGroup(SimpleNamespace(db=db,get_cog=lambda _:cog))
        category=SimpleNamespace(id=50,name='Support')
        inter=SimpleNamespace(guild=guild,user=FakeMember(4),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        cfg={'channels':{'ticket_move_category_ids':['50']}}
        with patch('cogs.ticket_categories.discord.Member',FakeMember),patch('cogs.ticket_categories.load_config',AsyncMock(return_value=cfg)),patch('cogs.ticket_categories.can_manage_specific_ticket',return_value=True),patch('cogs.ticket_categories.can_manage_config',AsyncMock(return_value=False)):
            await group.perform_move(inter,category,True)
            channel.edit.assert_awaited_once()
            self.assertFalse(channel.edit.await_args.kwargs['sync_permissions'])
            channel.edit.reset_mock()
            await group.perform_move(inter,category,False)
            channel.edit.assert_not_awaited()
            self.assertIn('Only Manager+',inter.response.send_message.await_args.args[0])

    async def test_sensitive_ticket_cannot_be_moved_by_unauthorised_staff(self):
        guild=SimpleNamespace(id=1)
        channel=SimpleNamespace(edit=AsyncMock())
        cog=SimpleNamespace(_ticket_or_error=AsyncMock(return_value=({'id':7,'status':'open','ticket_type':'staff_report'},guild,channel)))
        group=TicketCategoriesGroup(SimpleNamespace(db=object(),get_cog=lambda _:cog))
        inter=SimpleNamespace(user=FakeMember(4),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.ticket_categories.discord.Member',FakeMember),patch('cogs.ticket_categories.load_config',AsyncMock(return_value={})),patch('cogs.ticket_categories.can_manage_specific_ticket',return_value=False):
            await group.perform_move(inter,SimpleNamespace(id=50),True)
        channel.edit.assert_not_awaited()
        self.assertIn('permission',inter.response.send_message.await_args.args[0])
