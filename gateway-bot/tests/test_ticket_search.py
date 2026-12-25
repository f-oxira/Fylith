import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from core.database import Database, now_epoch
from cogs.tickets import TicketGroup


class TicketSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.temp.name) / "ticket-search.sqlite3"))
        await self.db.init()
        for row in (
            ("t-1", "open", "general", "support question", 0),
            ("t-2", "closed", "staff_report", "private report", 0),
            ("t-test", "open", "general", "test-only", 1),
        ):
            channel_id, status, kind, subject, is_test = row
            await self.db.execute(
                "INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,subject,status,created_at,is_test) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("1", channel_id, kind, "44", subject, status, "2026-12-01T00:00:00+00:00", is_test),
            )
        self.member = SimpleNamespace(id=44, display_name="Alice")
        self.cog = SimpleNamespace(db=self.db)
        self.group = TicketGroup(name="ticket", description="tickets", cog=self.cog)

    async def asyncTearDown(self):
        await self.db.close()
        self.temp.cleanup()

    def interaction(self, user):
        return SimpleNamespace(
            guild=SimpleNamespace(id=1),
            user=user,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def invoke(self, interaction, status=None):
        command = self.group.get_command("search")
        await command.callback(self.group, interaction, self.member, status)

    async def test_manager_search_is_private_excludes_test_records_and_reports_matches(self):
        class Manager:
            pass
        interaction = self.interaction(Manager())
        with patch("cogs.tickets.discord.Member", Manager), patch(
            "cogs.tickets.load_config", new=AsyncMock(return_value={"roles": {}})
        ), patch("cogs.tickets.sensitive_manager", return_value=True):
            await self.invoke(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        interaction.followup.send.assert_awaited_once()
        result = interaction.followup.send.await_args
        description = result.kwargs["embed"].description
        self.assertIn("support question", description)
        self.assertIn("private report", description)
        self.assertNotIn("test-only", description)
        self.assertEqual(result.kwargs["ephemeral"], True)
        allowed = result.kwargs["allowed_mentions"]
        self.assertFalse(allowed.users)
        self.assertFalse(allowed.roles)
        self.assertFalse(allowed.everyone)

    async def test_stale_command_privately_lists_only_old_open_support_tickets(self):
        class Manager:
            pass
        cutoff=now_epoch()-8*86400
        fixtures=(
            ('stale-general','1','general','open',0,cutoff,'Need help @everyone'),
            ('recent-general','1','general','open',0,now_epoch()-2*86400,'Recent'),
            ('stale-report','1','staff_report','open',0,cutoff,'Private report'),
            ('stale-winner','1','winner','open',0,cutoff,'Winner ticket'),
            ('stale-test','1','general','open',1,cutoff,'Test'),
            ('stale-other','2','general','open',0,cutoff,'Other guild'),
            ('stale-closed','1','general','closed',0,cutoff,'Closed'),
        )
        for channel_id,guild_id,kind,status,is_test,activity,subject in fixtures:
            await self.db.execute(
                'INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,subject,status,created_at,is_test,last_activity_at) VALUES(?,?,?,?,?,?,?,?,?)',
                (guild_id,channel_id,kind,'44',subject,status,'2026-12-01T00:00:00+00:00',is_test,activity),
            )
        interaction=self.interaction(Manager())
        with patch('cogs.tickets.discord.Member',Manager),patch(
            'cogs.tickets.load_config',new=AsyncMock(return_value={'roles':{}})
        ),patch('cogs.tickets.sensitive_manager',return_value=True):
            await self.group.get_command('stale').callback(self.group,interaction,7)
        kwargs=interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        self.assertFalse(kwargs['allowed_mentions'].everyone)
        description=kwargs['embed'].description
        self.assertIn('Need help',description)
        self.assertIn('1 matching ticket(s)',kwargs['embed'].footer.text)
        self.assertNotIn('@everyone',description)
        for excluded in ('recent-general','stale-report','stale-winner','stale-test','stale-other','stale-closed'):
            self.assertNotIn(excluded,description)

    def test_ticket_command_line_helper_respects_discord_embed_limit(self):
        from cogs.tickets import _bounded_lines
        description=_bounded_lines([f'line {index} '+('x'*500) for index in range(20)])
        self.assertLessEqual(len(description),3900)
        self.assertTrue(description.endswith('…'))

    async def test_members_can_privately_find_only_their_own_server_tickets(self):
        class Member:
            id=44
        await self.db.execute(
            'INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,subject,status,created_at,is_test) VALUES(?,?,?,?,?,?,?,?)',
            ('2','other-guild','general','44','Wrong guild','open','2026-12-01',0),
        )
        await self.db.execute(
            'INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,subject,status,created_at,is_test) VALUES(?,?,?,?,?,?,?,?)',
            ('1','other-user','general','99','Not mine','open','2026-12-01',0),
        )
        interaction=self.interaction(Member())
        with patch('cogs.tickets.discord.Member',Member):
            await self.group.get_command('mine').callback(self.group,interaction)
        kwargs=interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        description=kwargs['embed'].description
        self.assertIn('support question',description)
        self.assertIn('private report',description)
        self.assertNotIn('test-only',description)
        self.assertNotIn('Wrong guild',description)
        self.assertNotIn('Not mine',description)
        self.assertIn('does not grant permission',kwargs['embed'].footer.text)
        self.assertFalse(kwargs['allowed_mentions'].users)

    async def test_unclaimed_queue_is_private_guild_scoped_and_excludes_sensitive_or_claimed(self):
        class Manager:
            pass
        rows=(
            ('unclaimed-general','1','general','open',0,None,None,'Second issue @everyone'),
            ('claimed-general','1','general','open',0,'55','55','Already claimed'),
            ('unclaimed-report','1','staff_report','open',0,None,None,'Confidential report'),
            ('unclaimed-other','2','general','open',0,None,None,'Other guild'),
            ('unclaimed-closed','1','general','closed',0,None,None,'Closed ticket'),
            ('unclaimed-test','1','general','open',1,None,None,'Test ticket'),
        )
        for channel_id,guild_id,kind,status,is_test,staff_id,claim_by,subject in rows:
            await self.db.execute(
                'INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,subject,status,created_at,is_test,staff_id,claim_by) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (guild_id,channel_id,kind,'44',subject,status,'2026-12-01T00:00:00+00:00',is_test,staff_id,claim_by),
            )
        interaction=self.interaction(Manager())
        with patch('cogs.tickets.discord.Member',Manager),patch(
            'cogs.tickets.load_config',new=AsyncMock(return_value={'roles':{}})
        ),patch('cogs.tickets.sensitive_manager',return_value=True):
            await self.group.get_command('unclaimed').callback(self.group,interaction)
        kwargs=interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        self.assertFalse(kwargs['allowed_mentions'].everyone)
        description=kwargs['embed'].description
        self.assertIn('support question',description)
        self.assertIn('Second issue',description)
        self.assertNotIn('@everyone',description)
        self.assertIn('2 unclaimed ticket(s)',kwargs['embed'].footer.text)
        for excluded in ('Already claimed','Confidential report','Other guild','Closed ticket','Test ticket'):
            self.assertNotIn(excluded,description)

    async def test_unclaimed_queue_requires_manager(self):
        class Member:
            pass
        interaction=self.interaction(Member())
        with patch('cogs.tickets.discord.Member',Member),patch(
            'cogs.tickets.load_config',new=AsyncMock(return_value={'roles':{}})
        ),patch('cogs.tickets.sensitive_manager',return_value=False):
            await self.group.get_command('unclaimed').callback(self.group,interaction)
        self.assertIn('Only Manager+',interaction.response.send_message.await_args.args[0])
        self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])

    async def test_stale_command_validates_days_and_rejects_non_managers(self):
        interaction=self.interaction(SimpleNamespace())
        await self.group.get_command('stale').callback(self.group,interaction,0)
        self.assertIn('1 to 365',interaction.response.send_message.await_args.args[0])
        self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])
        class Member:
            pass
        denied=self.interaction(Member())
        with patch('cogs.tickets.discord.Member',Member),patch(
            'cogs.tickets.load_config',new=AsyncMock(return_value={'roles':{}})
        ),patch('cogs.tickets.sensitive_manager',return_value=False):
            await self.group.get_command('stale').callback(self.group,denied,7)
        self.assertIn('Only Manager+',denied.response.send_message.await_args.args[0])

    async def test_status_filter_is_parameterized_and_returns_only_matching_rows(self):
        class Manager:
            pass
        interaction = self.interaction(Manager())
        open_choice = discord.app_commands.Choice(name="Open tickets", value="open")
        with patch("cogs.tickets.discord.Member", Manager), patch(
            "cogs.tickets.load_config", new=AsyncMock(return_value={"roles": {}})
        ), patch("cogs.tickets.sensitive_manager", return_value=True):
            await self.invoke(interaction, open_choice)
        description = interaction.followup.send.await_args.kwargs["embed"].description
        self.assertIn("support question", description)
        self.assertNotIn("private report", description)
        self.assertNotIn("test-only", description)

    async def test_non_manager_cannot_search_private_ticket_metadata(self):
        class Member:
            pass
        interaction = self.interaction(Member())
        with patch("cogs.tickets.discord.Member", Member), patch(
            "cogs.tickets.load_config", new=AsyncMock(return_value={"roles": {}})
        ), patch("cogs.tickets.sensitive_manager", return_value=False):
            await self.invoke(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertIn("Only Manager+", interaction.response.send_message.await_args.args[0])
        interaction.response.defer.assert_not_awaited()
        interaction.followup.send.assert_not_awaited()

    async def test_ticket_info_exposes_claim_audit_without_leaking_local_path(self):
        class Manager:
            pass
        ticket = {
            "id": 17, "creator_id": "44", "subject": "Help", "ticket_type": "general",
            "status": "open", "created_at": "2026-12-01", "closed_at": None,
            "closed_by": None, "staff_id": "55", "claim_by": "55", "claim_at": "2026-12-02",
            "claim_reason": "Taking ownership <@everyone>", "transcript_dm_status": "sent",
            "transcript_drive_file_id": "/private/data/transcript.txt",
            "transcript_channel_id": "888", "transcript_message_id": "999",
        }
        guild = SimpleNamespace(id=1, get_member=lambda _member_id: None)
        channel = SimpleNamespace(id=66)
        self.cog._ticket_or_error = AsyncMock(return_value=(ticket, guild, channel))
        interaction = self.interaction(Manager())
        interaction.guild = guild
        interaction.channel = channel
        with patch("cogs.tickets.discord.Member", Manager), patch(
            "cogs.tickets.load_config", new=AsyncMock(return_value={"roles": {}})
        ), patch("cogs.tickets.can_manage_specific_ticket", return_value=True):
            await self.group.get_command("info").callback(self.group, interaction)
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        rendered = "\\n".join(f"{field.name}: {field.value}" for field in embed.fields)
        self.assertIn("Claimed at", rendered)
        self.assertIn("Taking ownership", rendered)
        self.assertIn("Saved locally and delivered", rendered)
        self.assertNotIn("/private/data/transcript.txt", rendered)
        self.assertFalse(interaction.response.send_message.await_args.kwargs["allowed_mentions"].everyone)

    async def test_ticket_creator_does_not_see_private_claim_reason(self):
        class Creator:
            id = 44
        ticket = {
            "id": 17, "creator_id": "44", "subject": "Help", "ticket_type": "general",
            "status": "open", "created_at": "2026-12-01", "closed_at": None,
            "closed_by": None, "staff_id": "55", "claim_by": "55", "claim_at": "2026-12-02",
            "claim_reason": "Internal staff handover detail", "transcript_dm_status": None,
            "transcript_drive_file_id": None, "transcript_channel_id": None,
            "transcript_message_id": None,
        }
        guild = SimpleNamespace(id=1, get_member=lambda _member_id: None)
        channel = SimpleNamespace(id=66)
        self.cog._ticket_or_error = AsyncMock(return_value=(ticket, guild, channel))
        interaction = self.interaction(Creator())
        interaction.guild = guild
        interaction.channel = channel
        with patch("cogs.tickets.discord.Member", Creator), patch(
            "cogs.tickets.load_config", new=AsyncMock(return_value={"roles": {}})
        ), patch("cogs.tickets.can_manage_specific_ticket", return_value=False):
            await self.group.get_command("info").callback(self.group, interaction)
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        rendered = "\\n".join(f"{field.name}: {field.value}" for field in embed.fields)
        self.assertIn("Claimed at", rendered)
        self.assertNotIn("Claim reason", rendered)
        self.assertNotIn("Internal staff handover detail", rendered)

    def test_command_is_registered_with_bounded_filter_choices(self):
        command = self.group.get_command("search")
        self.assertIsNotNone(command)
        choices = {choice.value for choice in command.parameters[1].choices}
        self.assertEqual(choices, {"all", "open", "closed"})
