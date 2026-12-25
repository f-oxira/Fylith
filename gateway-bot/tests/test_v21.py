import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs.tickets import OpenTicketView

class V21Tests(unittest.IsolatedAsyncioTestCase):
    async def test_request_pings_ticket_creator_only(self):
        ticket={'id':1,'status':'open','creator_id':'123','staff_id':None,'ticket_type':'winner'}
        channel=SimpleNamespace(id=4,send=AsyncMock());guild=SimpleNamespace(id=1)
        cog=SimpleNamespace(_close_locks={},db=SimpleNamespace(execute_changed=AsyncMock(return_value=1)),_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)))
        bot=SimpleNamespace(get_cog=lambda _:cog)
        member=SimpleNamespace(id=456)
        inter=SimpleNamespace(user=member,response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        view=OpenTicketView(bot)
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.can_manage_specific_ticket',return_value=True),patch('cogs.tickets.load_config',AsyncMock(return_value={})):
            await view.request_close.callback(inter)
        self.assertIn('<@123>',channel.send.await_args.args[0])
        allowed=channel.send.await_args.kwargs['allowed_mentions']
        self.assertEqual([u.id for u in allowed.users],[123]);self.assertFalse(allowed.everyone);self.assertFalse(allowed.roles)
    async def test_creator_cannot_request_and_no_deadline_is_written(self):
        ticket={'id':1,'status':'open','creator_id':'123','staff_id':None,'ticket_type':'winner'}
        channel=SimpleNamespace(id=4,send=AsyncMock());guild=SimpleNamespace(id=1)
        cog=SimpleNamespace(_close_locks={},db=SimpleNamespace(execute_changed=AsyncMock()),_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)))
        inter=SimpleNamespace(user=SimpleNamespace(id=123),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.can_manage_specific_ticket',return_value=False),patch('cogs.tickets.load_config',AsyncMock(return_value={})):
            await OpenTicketView(SimpleNamespace(get_cog=lambda _:cog)).request_close.callback(inter)
        cog.db.execute_changed.assert_not_awaited();channel.send.assert_not_awaited()
        self.assertIn('cannot request',inter.response.send_message.await_args.args[0])
    async def test_duplicate_request_does_not_reset_deadline(self):
        ticket={'id':1,'status':'open','creator_id':'123','staff_id':None,'ticket_type':'winner'}
        channel=SimpleNamespace(id=4,send=AsyncMock());guild=SimpleNamespace(id=1)
        cog=SimpleNamespace(_close_locks={},db=SimpleNamespace(execute_changed=AsyncMock(return_value=0)),_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)))
        inter=SimpleNamespace(user=SimpleNamespace(id=456),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.can_manage_specific_ticket',return_value=True),patch('cogs.tickets.load_config',AsyncMock(return_value={})):
            await OpenTicketView(SimpleNamespace(get_cog=lambda _:cog)).request_close.callback(inter)
        channel.send.assert_not_awaited();self.assertIn('already pending',inter.followup.send.await_args.args[0])
