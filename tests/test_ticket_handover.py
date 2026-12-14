import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from core.config_store import load_config
from core.database import Database
from core.handover import handover_embed, handover_permission_plan
from cogs.handover import Handover, HandoverConfigGroup, HandoverGroup
import test_v2823_privacy_staff as f


class HandoverDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / 'db.sqlite3'))
        await self.db.init()
        self.channel_ids = {}

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def make_ticket(self, *, ticket_type='general', category='30', is_test=0, manager_only=0, status='open'):
        channel_id = str(20 + len(self.channel_ids))
        ticket_id = await self.db.create_managed_ticket(
            '1', channel_id, ticket_type, '10', category, 'subject', {'r:1': [0, 1]})
        self.channel_ids[ticket_id] = channel_id
        await self.db.execute(
            'UPDATE tickets SET status=?,is_test=?,reopened_manager_only=?,claim_by=?,staff_id=?,claim_at=?,claim_reason=?,claim_snapshot=? WHERE id=?',
            (status, is_test, manager_only, '44', '44', 'stamp', 'claim reason', '{}', ticket_id))
        return ticket_id

    async def begin_event(self, ticket_id, target='40', actor='50', reason='reason', info='info'):
        return await self.db.create_ticket_handover_event(
            '1', ticket_id, self.channel_ids[ticket_id], target, actor, reason, info,
            before_overwrites={'r:1': [0, 1024]},
            desired_overwrites={'r:1': [0, 1024], 'm:10': [3072, 0]},
            target_baseline={'r:1': [0, 1024]},
        )

    async def test_confirmed_handover_atomically_changes_category_releases_claim_and_audits(self):
        ticket_id = await self.make_ticket()
        event_id = await self.db.create_ticket_handover_event(
            '1', ticket_id, self.channel_ids[ticket_id], '40', '50',
            'Needs billing expertise', 'Customer was charged twice.',
            before_overwrites={'r:1': [0, 1024]},
            desired_overwrites={'r:1': [0, 1024], 'm:10': [3072, 0]},
            target_baseline={'r:1': [0, 1024], 'r:2': [2048, 0]},
        )
        await self.db.complete_ticket_handover(
            event_id,
            category_id='40',
            category_baseline={'r:1': [0, 1024], 'r:2': [2048, 0]},
            observed_channel={'r:1': [0, 1024], 'r:2': [2048, 0], 'm:10': [3072, 0]},
        )
        ticket = await self.db.fetchone('SELECT * FROM tickets WHERE id=?', (ticket_id,))
        self.assertEqual(ticket['category_id'], '40')
        self.assertIsNone(ticket['staff_id'])
        self.assertIsNone(ticket['claim_by'])
        self.assertIsNone(ticket['claim_snapshot'])
        event = await self.db.fetchone('SELECT * FROM ticket_handover_history WHERE id=?', (event_id,))
        self.assertEqual((event['state'], event['previous_claim_id']), ('moved', '44'))
        self.assertEqual(event['before_overwrites'], '{"r:1":[0,1024]}')
        self.assertEqual(event['desired_overwrites'], '{"m:10":[3072,0],"r:1":[0,1024]}')
        self.assertEqual(event['target_baseline'], '{"r:1":[0,1024],"r:2":[2048,0]}')
        registry = await self.db.fetchone('SELECT * FROM ticket_category_refresh WHERE ticket_id=?', (ticket_id,))
        self.assertEqual(registry['category_id'], '40')
        self.assertEqual(registry['baseline'], '{"r:1":[0,1024],"r:2":[2048,0]}')
        audit = await self.db.fetchone('SELECT * FROM ticket_category_refresh_audit WHERE ticket_id=?', (ticket_id,))
        self.assertEqual(audit['action'], 'handover')
        self.assertEqual(audit['observed_category'], '40')
        self.assertEqual(audit['observed_channel'], '{"m:10":[3072,0],"r:1":[0,1024],"r:2":[2048,0]}')
        history = await self.db.fetchone('SELECT action,actor_id FROM ticket_status_history WHERE ticket_id=?', (ticket_id,))
        self.assertEqual((history['action'], history['actor_id']), ('handover', '50'))
        with self.assertRaisesRegex(ValueError, 'uncertain result'):
            await self.begin_event(ticket_id, target='41', actor='51', reason='next transfer', info='notes')

    async def test_unresolved_intent_prevents_a_second_handover(self):
        ticket_id = await self.make_ticket()
        event_id = await self.begin_event(ticket_id)
        with self.assertRaisesRegex(ValueError, 'uncertain result'):
            await self.begin_event(ticket_id, target='41', actor='51', reason='reason 2', info='info 2')
        await self.db.set_ticket_handover_state(event_id, 'uncertain', error='Unknown Discord outcome')
        with self.assertRaisesRegex(ValueError, 'uncertain result'):
            await self.begin_event(ticket_id, target='41', actor='51', reason='reason 2', info='info 2')
        await self.db.set_ticket_handover_state(event_id, 'notice_uncertain', error='Note delivery is unknown')
        with self.assertRaisesRegex(ValueError, 'uncertain result'):
            await self.begin_event(ticket_id, target='41', actor='51', reason='reason 2', info='info 2')

    async def test_closed_special_test_and_manager_only_tickets_are_rejected(self):
        cases = [
            ('general', '30', 0, 0, 'closed'),
            ('staff_report', '30', 0, 0, 'open'),
            ('winner', '30', 0, 0, 'open'),
            ('general', '30', 1, 0, 'open'),
            ('general', '30', 0, 1, 'open'),
        ]
        for case in cases:
            ticket_id = await self.make_ticket(
                ticket_type=case[0], category=case[1], is_test=case[2], manager_only=case[3], status=case[4])
            with self.subTest(case=case), self.assertRaises(ValueError):
                await self.begin_event(ticket_id)

    async def test_same_category_is_rejected(self):
        ticket_id = await self.make_ticket()
        with self.assertRaisesRegex(ValueError, 'already in that category'):
            await self.begin_event(ticket_id, target='30')


class HandoverInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_perform_handover_checks_sync_response_state(self):
        response = SimpleNamespace(is_done=Mock(return_value=False), defer=AsyncMock())
        interaction = SimpleNamespace(
            response=response,
            followup=SimpleNamespace(send=AsyncMock()),
            channel_id=123,
        )
        bot = SimpleNamespace(get_cog=lambda _name: None)

        await Handover(bot).perform_handover(interaction, 456, 'reason', 'notes')

        response.is_done.assert_called_once_with()
        response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        interaction.followup.send.assert_awaited_once()


class HandoverHelpersTests(unittest.TestCase):
    def test_destination_overwrites_are_copied_then_owner_and_bot_access_restored(self):
        everyone, staff = f.Role(1), f.Role(2)
        owner, bot_member = f.Member(10), f.Member(99, bot=True)
        category = f.Category(40, {
            everyone: discord.PermissionOverwrite(view_channel=False),
            staff: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
        })
        category.visible = {2, 10, 99}
        guild = SimpleNamespace(
            default_role=everyone,
            get_role=lambda ident: {1: everyone, 2: staff}.get(ident),
        )
        with patch('discord.Role', f.Role):
            overwrites, baseline = handover_permission_plan(guild, category, owner, bot_member)
        self.assertEqual(baseline, {'r:1': [0, 1024], 'r:2': [35840, 0]})
        self.assertTrue(overwrites[everyone].view_channel is False)
        self.assertTrue(overwrites[staff].send_messages)
        self.assertTrue(overwrites[owner].view_channel)
        self.assertTrue(overwrites[owner].send_messages)
        self.assertTrue(overwrites[bot_member].view_channel)
        self.assertTrue(overwrites[bot_member].send_messages)
        self.assertEqual(len([key for key in overwrites if getattr(key, 'id', None) == owner.id]), 1)

    def test_handover_embed_escapes_user_supplied_mentions(self):
        event = {
            'id': 3, 'ticket_id': 7, 'actor_id': '50',
            'reason': 'Please alert @everyone', 'info': 'Contact <@123> and @here',
        }
        embed = handover_embed(event, source_name='Support', target_name='Billing')
        self.assertIn('Please alert @\u200beveryone', embed.description)
        self.assertIn('<@123>', embed.description)
        self.assertIn('@\u200bhere', embed.description)
        self.assertIn('Handover #3', embed.footer.text)

    def test_commands_have_staff_handover_and_configuration_subcommands(self):
        handover = HandoverGroup(None)
        config = HandoverConfigGroup(None)
        self.assertEqual([command.name for command in handover.commands], ['category'])
        self.assertEqual(
            {command.name for command in config.commands},
            {'add', 'remove', 'list', 'status', 'resolve', 'view'},
        )

    def test_handover_destination_config_defaults_to_empty(self):
        config = __import__('core.config_store', fromlist=['DEFAULT_CONFIG']).DEFAULT_CONFIG
        self.assertEqual(config['channels']['handover_category_ids'], [])


if __name__ == '__main__':
    unittest.main()
