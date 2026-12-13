import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs.tickets import request_ticket_close

class CloseRequestMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_request_message_includes_member_close_button(self):
        ticket={'id':7,'status':'open','close_due_at':None,'creator_id':'10'}
        channel=SimpleNamespace(id=44,send=AsyncMock())
        guild=SimpleNamespace(id=1)
        db=SimpleNamespace(execute_changed=AsyncMock(return_value=1),execute=AsyncMock())
        cog=SimpleNamespace(db=db,_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)),_close_locks={})
        bot=SimpleNamespace(get_cog=lambda _:cog)
        interaction=SimpleNamespace(user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})),patch('cogs.tickets.can_manage_specific_ticket',return_value=True):
            await request_ticket_close(bot,interaction)
        channel.send.assert_awaited_once()
        kwargs=channel.send.await_args.kwargs
        self.assertIn('ticket:creator-close',[item.custom_id for item in kwargs['view'].children])
        self.assertIn('Close my ticket',channel.send.await_args.args[0])
        interaction.followup.send.assert_awaited_once()

class RestoreCloseRequestButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_legacy_close_request_gets_button_once_after_update(self):
        import tempfile
        from pathlib import Path
        from core.database import Database, now_iso
        from core.utils import now_epoch
        from cogs.tickets import Tickets
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db')); await db.init()
            try:
                due=now_epoch()+3600
                tid=await db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,close_due_at,close_requested_by) VALUES(?,?,?,?,?,?,?,?)",('1','44','general','10','open',now_iso(),due,'20'))
                message=SimpleNamespace(id=777)
                channel=SimpleNamespace(id=44,send=AsyncMock(return_value=message))
                guild=SimpleNamespace(id=1,get_channel=lambda cid:channel)
                bot=SimpleNamespace(db=db,get_guild=lambda gid:guild,log_event=AsyncMock())
                cog=Tickets(bot)
                self.assertEqual(await cog.restore_close_request_buttons(),1)
                self.assertEqual(await cog.restore_close_request_buttons(),0)
                channel.send.assert_awaited_once()
                self.assertIn('ticket:creator-close',[item.custom_id for item in channel.send.await_args.kwargs['view'].children])
                self.assertEqual((await db.fetchone('SELECT close_request_message_id FROM tickets WHERE id=?',(tid,)))['close_request_message_id'],'777')
            finally: await db.close()
