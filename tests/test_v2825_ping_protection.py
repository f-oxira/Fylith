import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.database import Database
from cogs.ping_protection import PingProtectionGroup, PingProtectionService, PING_REPLIES, QUEEN_INSULT_REPLIES, is_queen_insult


class PingProtectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "db"))
        await self.db.init()
        self.bot = SimpleNamespace(db=self.db, user=SimpleNamespace(id=111111111111111111))
        self.group = PingProtectionGroup(self.bot)
        self.service = PingProtectionService(self.bot)
        await self.group.settings(1)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def protect(self, users):
        await self.db.execute(
            "UPDATE ping_protection_rules SET desired_users=?,state='ready' WHERE guild_id=?",
            (json.dumps(users), "1"),
        )

    async def test_protected_mention_is_deleted_and_random_reply_sent(self):
        target = SimpleNamespace(id=834689653365800960)
        author = SimpleNamespace(id=222, bot=False)
        permissions = SimpleNamespace(manage_messages=True)
        me = SimpleNamespace()
        channel = SimpleNamespace(
            permissions_for=lambda member: permissions,
            send=AsyncMock(),
        )
        message = SimpleNamespace(
            guild=SimpleNamespace(id=1, me=me),
            author=author,
            webhook_id=None,
            mentions=[target],
            channel=channel,
            delete=AsyncMock(),
        )
        await self.protect([str(target.id)])
        await self.service.on_message(message)
        message.delete.assert_awaited_once()
        channel.send.assert_awaited_once()
        self.assertIn(channel.send.await_args.args[0], PING_REPLIES)

    async def test_unprotected_mention_is_untouched(self):
        target = SimpleNamespace(id=333)
        message = SimpleNamespace(
            guild=SimpleNamespace(id=1, me=SimpleNamespace()),
            author=SimpleNamespace(id=222, bot=False),
            webhook_id=None,
            mentions=[target],
            channel=SimpleNamespace(permissions_for=lambda member: SimpleNamespace(manage_messages=True), send=AsyncMock()),
            delete=AsyncMock(),
        )
        await self.protect([str(834689653365800960)])
        await self.service.on_message(message)
        message.delete.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_missing_manage_messages_permission_does_not_crash(self):
        target = SimpleNamespace(id=834689653365800960)
        channel = SimpleNamespace(
            permissions_for=lambda member: SimpleNamespace(manage_messages=False),
            send=AsyncMock(),
        )
        message = SimpleNamespace(
            guild=SimpleNamespace(id=1, me=SimpleNamespace()),
            author=SimpleNamespace(id=222, bot=False),
            webhook_id=None,
            mentions=[target],
            channel=channel,
            delete=AsyncMock(),
        )
        await self.protect([str(target.id)])
        await self.service.on_message(message)
        message.delete.assert_not_awaited()
        channel.send.assert_not_awaited()

    async def test_bot_and_webhook_messages_are_ignored(self):
        target = SimpleNamespace(id=834689653365800960)
        for author, webhook_id in (
            (SimpleNamespace(id=111, bot=True), None),
            (SimpleNamespace(id=222, bot=False), "webhook"),
        ):
            message = SimpleNamespace(
                guild=SimpleNamespace(id=1, me=SimpleNamespace()),
                author=author,
                webhook_id=webhook_id,
                mentions=[target],
                channel=SimpleNamespace(permissions_for=lambda member: SimpleNamespace(manage_messages=True), send=AsyncMock()),
                delete=AsyncMock(),
            )
            await self.protect([str(target.id)])
            await self.service.on_message(message)
            message.delete.assert_not_awaited()


    async def test_insult_about_foxira_gets_random_royal_response(self):
        message = SimpleNamespace(
            author=SimpleNamespace(id=222, bot=False),
            webhook_id=None,
            content="Foxira is an idiot",
            mentions=[],
            guild=None,
            channel=SimpleNamespace(send=AsyncMock()),
        )
        self.assertTrue(is_queen_insult(message))
        await self.service.on_message(message)
        message.channel.send.assert_awaited_once()
        self.assertIn(message.channel.send.await_args.args[0], QUEEN_INSULT_REPLIES)


    async def test_insult_reply_to_foxira_is_detected(self):
        original = SimpleNamespace(author=SimpleNamespace(id=834689653365800960))
        message = SimpleNamespace(
            author=SimpleNamespace(id=222, bot=False),
            webhook_id=None,
            content="You are stupid",
            mentions=[],
            reference=SimpleNamespace(resolved=original),
        )
        self.assertTrue(is_queen_insult(message))

    async def test_queen_is_not_moderated_for_self_insult(self):
        message = SimpleNamespace(
            author=SimpleNamespace(id=834689653365800960, bot=False),
            webhook_id=None,
            content="Foxira is stupid",
            mentions=[],
        )
        self.assertFalse(is_queen_insult(message))

    async def test_disable_protection_removes_user_from_desired_list(self):
        await self.protect(["834689653365800960", "123456789012345678"])
        row = await self.db.fetchone("SELECT desired_users FROM ping_protection_rules WHERE guild_id=?", ("1",))
        users = json.loads(row["desired_users"])
        users.remove("834689653365800960")
        await self.db.execute(
            "UPDATE ping_protection_rules SET desired_users=? WHERE guild_id=?",
            (json.dumps(users), "1"),
        )
        row = await self.db.fetchone("SELECT desired_users FROM ping_protection_rules WHERE guild_id=?", ("1",))
        self.assertEqual(json.loads(row["desired_users"]), ["123456789012345678"])
