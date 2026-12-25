import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from core.database import Database, now_epoch
from cogs.giveaways import GiveawayGroup


class ActiveGiveawayCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.temp.name) / "giveaway-active.sqlite3"))
        await self.db.init()
        now = now_epoch()
        for guild, prize, status, ends, channel, message in (
            ("1", "Current <@everyone> prize", "active", now + 3600, "12345", "56789"),
            ("1", "Expired but not finalized", "active", now - 60, "12345", "56790"),
            ("1", "Already ended", "ended", now + 3600, "12345", "56791"),
            ("2", "Different server", "active", now + 3600, "12345", "56792"),
        ):
            await self.db.execute(
                "INSERT INTO giveaways(guild_id,prize,host_id,channel_id,message_id,duration,winner_count,status,ends_at_epoch,created_at) "
                "VALUES(?,?,?,?,?,3600,1,?,?,?)",
                (guild, prize, "777", channel, message, status, ends, "2026-12-01T00:00:00+00:00"),
            )
        self.group = GiveawayGroup(name="gw", description="giveaway", cog=SimpleNamespace(db=self.db))

    async def asyncTearDown(self):
        await self.db.close()
        self.temp.cleanup()

    async def test_active_list_is_guild_scoped_and_excludes_expired_or_ended(self):
        interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1),
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await self.group.get_command("active").callback(self.group, interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        interaction.followup.send.assert_awaited_once()
        result = interaction.followup.send.await_args.kwargs
        description = result["embed"].description
        self.assertIn("Current", description)
        self.assertIn("open giveaway", description)
        self.assertNotIn("Expired", description)
        self.assertNotIn("Already ended", description)
        self.assertNotIn("Different server", description)
        self.assertIn("<@\u200beveryone>", description)
        self.assertTrue(result["ephemeral"])
        allowed = result["allowed_mentions"]
        self.assertFalse(allowed.everyone)
        self.assertFalse(allowed.users)
        self.assertFalse(allowed.roles)

    async def test_history_is_private_guild_scoped_and_omits_winner_data(self):
        for guild,prize,host_id,status,message_id,winners,completed_at in (
            ('1','Completed <@everyone>','777','completed','901','[123456]','2026-12-05T00:00:00+00:00'),
            ('1','Other host prize','888','completed','902','[987654]','2026-12-04T00:00:00+00:00'),
            ('2','Different guild','777','completed','903','[555555]','2026-12-06T00:00:00+00:00'),
            ('1','Still running','777','active','904','[]',None),
        ):
            await self.db.execute(
                'INSERT INTO giveaways(guild_id,prize,host_id,channel_id,message_id,duration,winner_count,winners,status,ends_at,created_at) VALUES(?,?,?,?,?,3600,1,?,?,?,?)',
                (guild,prize,host_id,'12345',message_id,winners,status,completed_at,'2026-12-01T00:00:00+00:00'),
            )
        class Manager:
            pass
        self.group.cog._can_manage=Mock(return_value=True)
        interaction=SimpleNamespace(
            guild=SimpleNamespace(id=1),user=Manager(),
            response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.giveaways.discord.Member',Manager),patch(
            'cogs.giveaways.load_config',new=AsyncMock(return_value={})
        ):
            await self.group.get_command('history').callback(self.group,interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
        result=interaction.followup.send.await_args.kwargs
        self.assertTrue(result['ephemeral'])
        description=result['embed'].description
        self.assertIn('Completed',description)
        self.assertIn('<@\u200beveryone>',description)
        self.assertIn('Other host prize',description)
        self.assertLess(description.index('Completed'),description.index('Other host prize'))
        self.assertNotIn('Different guild',description)
        self.assertNotIn('Still running',description)
        self.assertNotIn('123456',description)
        self.assertNotIn('987654',description)
        self.assertFalse(result['allowed_mentions'].everyone)

        interaction.followup.send.reset_mock()
        host=SimpleNamespace(id=777,guild=interaction.guild)
        with patch('cogs.giveaways.discord.Member',Manager),patch(
            'cogs.giveaways.load_config',new=AsyncMock(return_value={})
        ):
            await self.group.get_command('history').callback(self.group,interaction,host)
        filtered=interaction.followup.send.await_args.kwargs['embed'].description
        self.assertIn('Completed',filtered)
        self.assertNotIn('Other host prize',filtered)

    async def test_history_truncates_oversized_embed_description(self):
        for index in range(21):
            await self.db.execute(
                'INSERT INTO giveaways(guild_id,prize,host_id,channel_id,message_id,duration,winner_count,status,created_at) VALUES(?,?,?,?,?,3600,1,\'completed\',?)',
                ('1',f'Prize {index} '+('x'*256),'777','12345',str(60000+index),'2026-12-01T00:00:00+00:00'),
            )
        class Manager:
            pass
        self.group.cog._can_manage=Mock(return_value=True)
        interaction=SimpleNamespace(
            guild=SimpleNamespace(id=1),user=Manager(),
            response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.giveaways.discord.Member',Manager),patch(
            'cogs.giveaways.load_config',new=AsyncMock(return_value={})
        ):
            await self.group.get_command('history').callback(self.group,interaction)
        kwargs=interaction.followup.send.await_args.kwargs
        self.assertLessEqual(len(kwargs['embed'].description),3900)
        self.assertIn('Showing the 20 most recently completed',kwargs['embed'].footer.text)

    async def test_history_requires_configured_creator_permission(self):
        class Member:
            pass
        self.group.cog._can_manage=Mock(return_value=False)
        interaction=SimpleNamespace(
            guild=SimpleNamespace(id=1),user=Member(),
            response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.giveaways.discord.Member',Member),patch(
            'cogs.giveaways.load_config',new=AsyncMock(return_value={})
        ):
            await self.group.get_command('history').callback(self.group,interaction)
        self.assertIn('Giveaway creator permission',interaction.response.send_message.await_args.args[0])
        interaction.response.defer.assert_not_awaited()
        interaction.followup.send.assert_not_awaited()

    def test_active_command_is_registered_on_the_existing_giveaway_group(self):
        self.assertIn("active", {command.name for command in self.group.commands})
        self.assertIn("history", {command.name for command in self.group.commands})
