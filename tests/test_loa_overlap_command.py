import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.database import Database
from cogs.loa import LOAGroup


class LOAOverlapCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.temp.name) / 'loa-overlaps.sqlite3'))
        await self.db.init()
        self.group = LOAGroup(SimpleNamespace(db=self.db))

    async def asyncTearDown(self):
        await self.db.close()
        self.temp.cleanup()

    async def insert(self, guild_id, user_id, start, end, status='approved', reviewed_at='2026-01-01T00:00:00+00:00'):
        await self.db.execute(
            'INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',
            (str(guild_id), str(user_id), start.isoformat(), end.isoformat(), 'private reason', status, '2026-01-01T00:00:00+00:00', reviewed_at),
        )

    async def test_overlap_report_is_private_guild_scoped_and_omits_reasons(self):
        today = datetime.datetime.now(datetime.timezone.utc).date()
        await self.insert(1, 10, today + datetime.timedelta(days=1), today + datetime.timedelta(days=3))
        await self.insert(1, 11, today + datetime.timedelta(days=3), today + datetime.timedelta(days=5), 'extension_requested')
        await self.insert(1, 12, today + datetime.timedelta(days=6), today + datetime.timedelta(days=7))
        await self.insert(1, 13, today + datetime.timedelta(days=2), today + datetime.timedelta(days=4), 'pending', None)
        await self.insert(2, 14, today + datetime.timedelta(days=2), today + datetime.timedelta(days=4))
        interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        with patch('cogs.loa.manager', new=AsyncMock(return_value=True)):
            await self.group.get_command('overlaps').callback(self.group, interaction, 7)
        kwargs = interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs['ephemeral'])
        self.assertFalse(kwargs['allowed_mentions'].users)
        description = kwargs['embed'].description
        self.assertIn('#1, #2', description)
        self.assertNotIn('#3', description)
        self.assertNotIn('#4', description)
        self.assertNotIn('#5', description)
        self.assertNotIn('private reason', description)
        self.assertIn('Only reviewed approved/extension/cancellation records', kwargs['embed'].footer.text)

    async def test_overlap_window_is_validated_and_manager_only(self):
        interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1), user=SimpleNamespace(id=9),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await self.group.get_command('overlaps').callback(self.group, interaction, 0)
        self.assertIn('Manager+', interaction.response.send_message.await_args.args[0])
        self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])

        with patch('cogs.loa.manager', new=AsyncMock(return_value=True)):
            await self.group.get_command('overlaps').callback(self.group, interaction, 0)
        self.assertIn('1 to 365', interaction.response.send_message.await_args.args[0])
