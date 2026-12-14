import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.database import Database
from cogs.notebook_commands import NotebookGroup


class FakeMember:
    def __init__(self, user_id):
        self.id = user_id


class NotebookGuideCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'bot.sqlite3'))
        await self.db.init()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_manager_can_configure_guide_channel_and_queue_existing_welcome_refresh(self):
        await self.db.execute("""INSERT INTO staff_onboarding_settings(guild_id,panel_channel_id,audit_channel_id)
            VALUES('1','10','11')""")
        await self.db.execute("""INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,notebook_id,
            notebook_state,resources_message_id,resources_state,updated_at)
            VALUES('1','20','30','completed','40','ready','50','sent',1)""")
        guild = SimpleNamespace(id=1)
        member = FakeMember(99)
        channel = SimpleNamespace(id=60, guild=guild, mention='<#60>')
        interaction = SimpleNamespace(
            guild=guild,
            user=member,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        group = NotebookGroup(SimpleNamespace(db=self.db))
        command = group.get_command('guidechannel')
        with patch('cogs.notebook_commands.discord.Member', FakeMember), patch(
            'cogs.notebook_commands.is_manager', AsyncMock(return_value=True)
        ):
            await command.callback(group, interaction, channel)
        settings = await self.db.fetchone("SELECT guide_channel_id FROM staff_onboarding_settings WHERE guild_id='1'")
        row = await self.db.fetchone("SELECT resources_state FROM staff_onboarding_members WHERE guild_id='1' AND user_id='20'")
        event = await self.db.fetchone("SELECT actor_id,kind,detail FROM staff_onboarding_events WHERE guild_id='1'")
        self.assertEqual(settings['guide_channel_id'], '60')
        self.assertEqual(row['resources_state'], 'dirty')
        self.assertEqual((event['actor_id'], event['kind'], event['detail']), ('99', 'guide_channel_configured', '60'))
        interaction.response.send_message.assert_awaited_once()
