import asyncio
import logging
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.giveaways import Giveaways, winner_allowed_mentions
from core.console_logging import AsyncConsoleHandler, ConsoleFormatter


class GiveawayMentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_announcement_deduplicates_host_and_winners(self):
        channel = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(get_channel=lambda _: channel)
        cog = Giveaways(SimpleNamespace(db=None))
        gw = {'id': 90, 'channel_id': '2', 'host_id': '5', 'prize': 'Prize'}
        for host_notify, host_id, expected in [(True, '5', [5, 6]), (False, '5', [5, 6]), (True, '9', [5, 6, 9]), (False, '9', [5, 6])]:
            gw['host_id'] = host_id
            await cog.announce_result(guild, gw, ['5', '6', '5'], {'giveaways': {'host_notify': host_notify}})
            mentions = channel.send.await_args.kwargs['allowed_mentions'].to_dict()
            self.assertEqual(mentions['users'], expected)
            self.assertEqual(mentions['parse'], [])
        self.assertEqual(winner_allowed_mentions(['5', 5, '6']).to_dict()['users'], [5, 6])

    async def test_create_winner_ticket_same_host_preserves_permissions_and_mentions(self):
        class Category:
            id = 40
        category = Category()
        category.overwrites = {}
        category.permissions_for = lambda _: SimpleNamespace(view_channel=False)
        botmember = discord.Object(id=99)
        everyone = discord.Object(id=1)
        winner = SimpleNamespace(name='winner', id=5)
        channel = SimpleNamespace(id=70, name='winner', mention='<#70>', send=AsyncMock(return_value=SimpleNamespace(id=80)))
        guild = SimpleNamespace(id=1, me=botmember, default_role=everyone, chunked=True, members=[],
                                get_channel=lambda _: category, get_member=lambda _: winner,
                                get_role=lambda _: None, create_text_channel=AsyncMock(return_value=channel))
        db = SimpleNamespace(get_giveaway_by_id=AsyncMock(return_value={'winner_tickets':'{}'}),
             reserve_winner_job=AsyncMock(return_value=True), fetchone=AsyncMock(return_value=None), execute=AsyncMock(), register_winner_channel=AsyncMock(),
             set_winner_message_id=AsyncMock())
        bot = SimpleNamespace(db=db, log_event=AsyncMock(), storage=SimpleNamespace(sync_database=AsyncMock()))
        cfg = {'channels': {'winner_ticket_category_id':'40', 'general_ticket_category_id':None, 'staff_report_category_id':None},
               'roles': {'staff_team_role_ids':[], 'high_staff_role_ids':[], 'ticket_manager_role_ids':[], 'ticket_close_role_ids':[]}}
        gw = {'id':90, 'host_id':'5', 'host_name':'Host', 'prize':'Prize', 'winner_count':1}
        with patch('discord.CategoryChannel', Category), patch('cogs.giveaways.load_config', AsyncMock(return_value=cfg)), \
             patch('cogs.giveaways.winner_high_roles', return_value=[]), \
             patch('cogs.giveaways.unique_channel_name', AsyncMock(return_value='winner')):
            result = await Giveaways(bot)._create_winner_ticket_locked(guild, gw, '5', cfg)
        self.assertEqual(result, '70')
        overwrites = guild.create_text_channel.await_args.kwargs['overwrites']
        permission = overwrites[discord.Object(id=5)]
        self.assertTrue(permission.read_message_history)
        self.assertTrue(permission.embed_links)
        self.assertEqual(channel.send.await_args.kwargs['allowed_mentions'].to_dict()['users'], [5])
        db.set_winner_message_id.assert_awaited_once_with(90, '5', '80')


class ConsoleLoggingTests(unittest.TestCase):
    def test_gateway_traceback_percent_signs_are_preserved(self):
        msg = 'Shard ID %s heartbeat blocked for more than %s seconds.\nLoop thread traceback (most recent call last):\n  log.info("value %s", value)\n'
        record = logging.LogRecord('discord.gateway', logging.WARNING, __file__, 1, msg, (None, 20), None)
        formatted = ConsoleFormatter('%(message)s').format(record)
        self.assertIn('Shard ID None heartbeat blocked for more than 20 seconds.', formatted)
        self.assertIn('log.info("value %s", value)', formatted)

    def test_blocked_console_does_not_block_producer_and_queue_is_bounded(self):
        entered, release = threading.Event(), threading.Event()
        class BlockedStream:
            def write(self, text):
                entered.set()
                release.wait(3)
            def flush(self): pass
        handler = AsyncConsoleHandler(BlockedStream(), capacity=1)
        logger = logging.getLogger('test.async.console')
        logger.propagate = False
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        try:
            logger.info('first')
            self.assertTrue(entered.wait(1))
            logger.info('second')
            logger.info('third')
            self.assertEqual(handler.dropped, 1)
            self.assertEqual(handler.queue.qsize(), 1)
        finally:
            release.set()
            handler.queue.join()
            logger.removeHandler(handler)
