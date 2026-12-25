import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from core.database import Database
from cogs.suggestions import SuggestionGroup


class SuggestionQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.temp.name) / 'suggestion-queue.sqlite3'))
        await self.db.init()
        self.group = SuggestionGroup(SimpleNamespace(db=self.db))

    async def asyncTearDown(self):
        await self.db.close()
        self.temp.cleanup()

    async def insert(self, guild_id, author_id, content, status, message_id):
        return await self.db.execute(
            'INSERT INTO suggestions(guild_id,author_id,content,status,message_id,created_at) VALUES(?,?,?,?,?,?)',
            (str(guild_id), str(author_id), content, status, message_id, '2026-12-01T00:00:00+00:00'),
        )

    def interaction(self, user):
        return SimpleNamespace(
            guild=SimpleNamespace(id=1), user=user,
            response=SimpleNamespace(send_message=AsyncMock()),
        )

    async def test_queue_is_private_guild_scoped_bounded_and_metadata_only(self):
        await self.insert(1, 701, 'secret suggestion body', 'pending', '5001')
        await self.insert(1, 702, 'already decided', 'approved', '5002')
        await self.insert(2, 703, 'different guild', 'pending', '5003')
        await self.insert(1, 704, 'message was never published', 'pending', None)

        class Manager:
            pass

        interaction = self.interaction(Manager())
        with patch('cogs.suggestions.discord.Member', Manager), patch(
            'cogs.suggestions.load_config', new=AsyncMock(return_value={})
        ), patch('cogs.suggestions.is_manager_plus', return_value=True):
            await self.group.get_command('queue').callback(self.group, interaction)

        kwargs = interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        self.assertFalse(kwargs['allowed_mentions'].everyone)
        description = kwargs['embed'].description
        self.assertIn('Suggestion #1', description)
        self.assertIn('701', description)
        self.assertNotIn('secret suggestion body', description)
        self.assertNotIn('already decided', description)
        self.assertNotIn('different guild', description)
        self.assertNotIn('message was never published', description)
        self.assertIn('suggestion text and voter data are not included', kwargs['embed'].footer.text)

    async def test_member_status_is_private_and_scoped_to_their_own_account(self):
        await self.insert(1, 701, 'private body', 'pending', '5001')
        await self.insert(1, 702, 'another person', 'approved', '5002')
        await self.insert(2, 701, 'another guild', 'denied', '5003')
        user = SimpleNamespace(id=701, bot=False)
        interaction = self.interaction(user)
        await self.group.get_command('mine').callback(self.group, interaction)
        kwargs = interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        description = kwargs['embed'].description
        self.assertIn('Suggestion #1', description)
        self.assertIn('pending', description)
        self.assertNotIn('another person', description)
        self.assertNotIn('another guild', description)
        self.assertNotIn('private body', description)
        self.assertFalse(kwargs['allowed_mentions'].everyone)

    async def test_non_manager_cannot_inspect_queue(self):
        class Member:
            pass

        interaction = self.interaction(Member())
        with patch('cogs.suggestions.discord.Member', Member), patch(
            'cogs.suggestions.load_config', new=AsyncMock(return_value={})
        ), patch('cogs.suggestions.is_manager_plus', return_value=False):
            await self.group.get_command('queue').callback(self.group, interaction)

        self.assertIn('Only Manager+', interaction.response.send_message.await_args.args[0])
        self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])
