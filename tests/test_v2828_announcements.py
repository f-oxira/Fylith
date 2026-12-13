import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.database import Database
from cogs.announcements import AnnounceGroup


class FakeMember:
    def __init__(self, id):
        self.id = id


class FakeRole:
    def __init__(self, id, mentionable=True):
        self.id = id
        self.mentionable = mentionable
        self.mention = f'<@&{id}>'

    def is_default(self):
        return False


class FakeChannel:
    def __init__(self, guild):
        self.guild = guild
        self.id = 2
        self.mention = '<#2>'
        self.send = AsyncMock()
        self.user_permission = False
        self.bot_permission = False

    def permissions_for(self, who):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True,
                               mention_everyone=self.bot_permission if who is self.guild.me else self.user_permission)


class AnnouncementMentionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'db'))
        await self.db.init()
        self.guild = SimpleNamespace(id=1, me=object(), get_role=lambda i: FakeRole(i, False) if i == 3 else None)
        self.channel = FakeChannel(self.guild)
        self.i = SimpleNamespace(guild=self.guild, user=FakeMember(4), channel=self.channel,
                                 response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                 followup=SimpleNamespace(send=AsyncMock()))
        self.group = AnnounceGroup(SimpleNamespace(db=self.db))
        self.patchers = [patch('cogs.announcements.discord.Member', FakeMember),
                         patch('cogs.announcements.discord.TextChannel', FakeChannel),
                         patch('cogs.announcements.manager', return_value=True)]
        for p in self.patchers:
            p.start()

    async def asyncTearDown(self):
        for p in self.patchers:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_mentions_are_disabled_by_default(self):
        await self.group.post(self.i, self.channel, text='@everyone <@123>')
        allowed = self.channel.send.await_args.kwargs['allowed_mentions']
        self.assertFalse(allowed.users)
        self.assertFalse(allowed.everyone)

    async def test_mention_opt_in_is_per_command_and_permission_checked(self):
        await self.group.post(self.i, self.channel, text='@everyone hello', mentions=True)
        self.channel.send.assert_not_awaited()
        self.assertIn('Mention Everyone', self.i.followup.send.await_args.args[0])
        self.channel.user_permission = self.channel.bot_permission = True
        await self.group.post(self.i, self.channel, text='@everyone hello', mentions=True)
        allowed = self.channel.send.await_args.kwargs['allowed_mentions']
        self.assertTrue(allowed.everyone)
        self.assertTrue(allowed.roles)
        self.assertTrue(allowed.users)

    async def test_embed_mention_opt_in_moves_only_mention_tokens_to_content(self):
        import discord
        self.channel.user_permission = self.channel.bot_permission = True
        embed = discord.Embed(title='Notice', description='Staff update <@44>')
        await self.group.post(self.i, self.channel, embed=embed, mentions=True)
        self.assertEqual(self.channel.send.await_args.kwargs['content'], '<@44>')
        self.assertEqual(self.channel.send.await_args.kwargs['embed'].description, 'Staff update <@44>')

    async def test_nonmentionable_role_requires_permissions(self):
        await self.group.post(self.i, self.channel, text='<@&3> hello', mentions=True)
        self.channel.send.assert_not_awaited()
        self.assertIn('Mention Everyone', self.i.followup.send.await_args.args[0])
        self.channel.user_permission = self.channel.bot_permission = True
        await self.group.post(self.i, self.channel, text='<@&3> hello', mentions=True)
        self.channel.send.assert_awaited_once()

    async def test_nonmanager_cannot_announce(self):
        with patch('cogs.announcements.manager', return_value=False):
            await self.group.post(self.i, self.channel, text='hello', mentions=True)
        self.channel.send.assert_not_awaited()
        self.assertIn('Only Manager+', self.i.response.send_message.await_args.args[0])
