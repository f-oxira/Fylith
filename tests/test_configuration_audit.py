import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.config_store import DEFAULT_CONFIG, deep_merge
from cogs.configuration import ConfigDashboard


class ConfigurationCommandAuditTests(unittest.IsolatedAsyncioTestCase):
    def make_interaction(self):
        role_objects = {
            10: SimpleNamespace(id=10, name="Manager", position=5),
            11: SimpleNamespace(id=11, name="High Staff", position=8),
            12: SimpleNamespace(id=12, name="Staff", position=2),
        }
        channel_objects = {
            20: SimpleNamespace(id=20, name="tickets"),
            21: SimpleNamespace(id=21, name="suggestions"),
        }
        guild = SimpleNamespace(
            id=1, name="Audit server", owner_id=100,
            get_role=lambda rid: role_objects.get(rid),
            get_channel=lambda cid: channel_objects.get(cid),
        )
        interaction = SimpleNamespace(
            guild=guild,
            user=SimpleNamespace(id=100),
            response=SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock()),
        )
        bot = SimpleNamespace(db=object())
        cog = ConfigDashboard(bot)
        return cog, interaction

    async def test_view_covers_configured_destinations_and_handles_invalid_ids(self):
        config = deep_merge(DEFAULT_CONFIG, {
            "roles": {"manager_role_ids": ["10", "garbage"], "staff_team_role_ids": ["12"]},
            "channels": {
                "general_ticket_category_id": "20",
                "suggestions_channel_id": "21",
                "suggestions_review_channel_id": "bad-channel-id",
                "ticket_move_category_ids": ["20", "999"],
                "handover_category_ids": ["broken"],
            },
            "stafflist": {"starting_role_id": "12"},
            "tickets": {"auto_transcript": False, "delete_on_close": True},
            "giveaways": {"entry_requirement": "member"},
            "blacklists": {"log_actions": False, "log_channel_id": "bad-log-id"},
        })
        cog, interaction = self.make_interaction()
        from unittest.mock import patch
        with patch("cogs.configuration.can_manage_exact_config", new=AsyncMock(return_value=True)), patch(
            "cogs.configuration.load_config", new=AsyncMock(return_value=config)
        ):
            await cog.open_config_view(interaction)

        interaction.response.send_message.assert_awaited_once()
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        rendered = "\n".join(f"{field.name}\n{field.value}" for field in embed.fields)
        for expected in (
            "Auto transcript: False", "Delete on close: True",
            "Role-based list starting role", "suggestions", "invalid (bad-channel-id)",
            "Ticket move categories", "Handover categories", "Entry requirement: member",
            "Action logging: False", "Invalid",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected.lower(), rendered.lower())
        self.assertLessEqual(len(embed.fields), 25)
        self.assertLessEqual(sum(len(f.name) + len(f.value) for f in embed.fields), 6000)
        allowed = interaction.response.send_message.await_args.kwargs["allowed_mentions"]
        self.assertFalse(allowed.users)
        self.assertFalse(allowed.roles)
        self.assertFalse(allowed.everyone)

    def test_reset_choices_match_the_server_side_allowlist(self):
        from cogs.configuration import CONFIG_RESET_SECTIONS
        group = ConfigDashboard.ConfigGroup(ConfigDashboard(SimpleNamespace(db=object())))
        reset = group.get_command("reset")
        self.assertEqual({choice.value for choice in reset.parameters[0].choices}, CONFIG_RESET_SECTIONS)

    async def test_reset_rejects_unknown_sections_and_only_opens_supported_modal(self):
        from unittest.mock import patch
        cog, interaction = self.make_interaction()
        with patch("cogs.configuration.can_manage_exact_config", new=AsyncMock(return_value=True)):
            await cog.open_reset(interaction, "typo")
        interaction.response.send_message.assert_awaited_once()
        self.assertIn("Choose a supported section", interaction.response.send_message.await_args.args[0])
        interaction.response.send_modal.assert_not_awaited()

        interaction.response.send_message.reset_mock()
        with patch("cogs.configuration.can_manage_exact_config", new=AsyncMock(return_value=True)):
            await cog.open_reset(interaction, "channels")
        interaction.response.send_modal.assert_awaited_once()
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertEqual(modal.title, "Reset channels")

    async def test_permissions_subcommand_has_distinct_authorization_explanation(self):
        config = deep_merge(DEFAULT_CONFIG, {
            "roles": {"manager_role_ids": ["10"], "high_staff_role_ids": ["11"]},
        })
        cog, interaction = self.make_interaction()
        from unittest.mock import patch
        with patch("cogs.configuration.can_manage_exact_config", new=AsyncMock(return_value=True)), patch(
            "cogs.configuration.load_config", new=AsyncMock(return_value=config)
        ):
            await cog.open_config_permissions(interaction)
        interaction.response.send_message.assert_awaited_once()
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        rendered = "\n".join(f"{field.name}: {field.value}" for field in embed.fields)
        self.assertIn("Higher roles alone do not inherit", rendered)
        self.assertIn("above the lowest existing configured Manager role", rendered)
        self.assertIn("configured bot operators", rendered)
        self.assertNotEqual(embed.title, "👁️ Current Configuration")
