import asyncio, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.database import Database, now_iso
from cogs.tickets import Tickets,TicketGroup

class CancelCloseTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_and_due_close_cannot_race(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                tid=await db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at,close_due_at) VALUES(?,?,?,?,?,?,?)",('1','4','general','10','open',now_iso(),1))
                bot=SimpleNamespace(db=db,log_event=AsyncMock());cog=Tickets(bot)
                channel=SimpleNamespace(id=4,send=AsyncMock());guild=SimpleNamespace(id=1)
                row=await db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,))
                cog._ticket_or_error=AsyncMock(return_value=(row,guild,channel))
                i=SimpleNamespace(user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
                group=TicketGroup(name='ticket',description='test',cog=cog)
                with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})),patch('cogs.tickets.can_manage_specific_ticket',return_value=True):
                    await group.get_command('cancel-close').callback(group,i)
                    result=await cog.close_ticket(guild,channel,SimpleNamespace(id=99),expected_due=1)
                self.assertIn('cancelled',result);self.assertIsNone((await db.fetchone('SELECT close_due_at FROM tickets WHERE id=?',(tid,)))['close_due_at'])
            finally: await db.close()

class ReopenTests(unittest.IsolatedAsyncioTestCase):
    async def test_reopen_restores_saved_permissions_and_denies_without_snapshot(self):
        import discord,json
        class Target:
            def __init__(self,id):self.id=id
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                tid=await db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)",('1','4','general','10','closed',now_iso()))
                bot=SimpleNamespace(db=db,log_event=AsyncMock());cog=Tickets(bot)
                role=Target(1);me=Target(9);creator=Target(10)
                guild=SimpleNamespace(id=1,default_role=role,me=me,get_role=lambda n:role if n==1 else None,get_member=lambda n:{9:me,10:creator}.get(n))
                channel=SimpleNamespace(id=4,name='closed',topic='closed',overwrites={},edit=AsyncMock(),send=AsyncMock())
                row=await db.fetchone('SELECT * FROM tickets WHERE id=?',(tid,));cog._ticket_or_error=AsyncMock(return_value=(row,guild,channel))
                def interaction():return SimpleNamespace(user=SimpleNamespace(id=20),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
                deny=discord.PermissionOverwrite(view_channel=False).pair();allow=discord.PermissionOverwrite(view_channel=True,send_messages=True).pair()
                snap=[{'id':1,'type':'role','allow':deny[0].value,'deny':deny[1].value},{'id':9,'type':'member','allow':allow[0].value,'deny':allow[1].value},{'id':10,'type':'member','allow':allow[0].value,'deny':allow[1].value}]
                with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})),patch('cogs.tickets.is_high_staff_plus',return_value=True):
                    i=interaction();await cog.reopen_ticket_interaction(i);self.assertIn('no saved',i.followup.send.await_args.args[0]);channel.edit.assert_not_awaited()
                    await db.execute('INSERT INTO ticket_reopen_snapshots VALUES(?,?,?,?)',(tid,'original','topic',json.dumps(snap)))
                    i=interaction();await cog.reopen_ticket_interaction(i)
                    self.assertEqual((await db.fetchone('SELECT status FROM tickets WHERE id=?',(tid,)))['status'],'open')
                    ow=channel.edit.await_args.kwargs['overwrites'];self.assertFalse(ow[role].view_channel);self.assertTrue(ow[creator].send_messages)
            finally: await db.close()

class WinnerArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_winner_ticket_staff_write_restriction(self):
        import discord
        from copy import deepcopy
        from core.config_store import DEFAULT_CONFIG
        class Role:
            def __init__(self,id,position):self.id=id;self.position=position
        normal=Role(10,1);high=Role(20,2);higher=Role(30,3);everyone=Role(1,0)
        host=SimpleNamespace(id=8,mention='<@8>');creator=SimpleNamespace(id=7)
        # Hashable placeholders emulate Discord entities.
        class Member:
            def __init__(self,id):self.id=id;self.mention=f'<@{id}>';self.name=f'user{id}'
        host,creator,botmember=Member(8),Member(7),Member(99)
        guild=SimpleNamespace(id=1,default_role=everyone,me=botmember,roles=[everyone,normal,high,higher],get_role=lambda n:{1:everyone,10:normal,20:high,30:higher}.get(n),get_member=lambda n:{8:host,7:creator,99:botmember}.get(n))
        cfg=deepcopy(DEFAULT_CONFIG);cfg['roles']['staff_team_role_ids']=['10'];cfg['roles']['high_staff_role_ids']=['20']
        ticket={'id':1,'status':'open','creator_id':'7','staff_id':'8','ticket_type':'winner','subject':'prize'}
        channel=SimpleNamespace(id=4,name='winner',topic=None,overwrites={},edit=AsyncMock(),send=AsyncMock())
        bot=SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(return_value=None),execute=AsyncMock(),execute_changed=AsyncMock(),close_ticket_record=AsyncMock(return_value=True)),log_event=AsyncMock())
        cog=Tickets(bot);cog.winner_ticket_host=AsyncMock(return_value='8');cog._get_ticket_from_channel=AsyncMock(return_value=ticket);cog.generate_transcript=AsyncMock(return_value=('','file','ok'));cog._upload_transcript_to_channel=AsyncMock(return_value=None)
        with patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)):
            await cog.close_ticket(guild,channel,host)
        ow=channel.edit.await_args.kwargs['overwrites']
        self.assertFalse(ow[normal].send_messages);self.assertTrue(ow[high].send_messages);self.assertTrue(ow[higher].send_messages);self.assertTrue(ow[host].send_messages)

class WinnerClaimTests(unittest.IsolatedAsyncioTestCase):
    async def test_unclaim_never_restores_old_insecure_snapshot(self):
        ticket={'id':1,'status':'open','ticket_type':'winner','staff_id':'8','claim_snapshot':'{"10":{"send_messages":true}}'}
        channel=SimpleNamespace(id=4,overwrites={},edit=AsyncMock());guild=SimpleNamespace(id=1)
        cog=SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(return_value=None),execute=AsyncMock()),_close_locks={},_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)),_get_ticket_from_channel=AsyncMock(return_value=ticket))
        group=TicketGroup(name='ticket',description='test',cog=cog)
        i=SimpleNamespace(user=SimpleNamespace(id=8),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})):
            await group.get_command('unclaim').callback(group,i)
        channel.edit.assert_not_awaited();self.assertIn('access rules are unchanged',i.followup.send.await_args.args[0])
    async def test_low_staff_cannot_claim_winner_ticket(self):
        ticket={'id':1,'status':'open','ticket_type':'winner','staff_id':None,'creator_id':'3'}
        channel=SimpleNamespace(id=4);guild=SimpleNamespace(id=1)
        cog=SimpleNamespace(db=None,_ticket_or_error=AsyncMock(return_value=(ticket,guild,channel)),winner_ticket_host=AsyncMock(return_value='8'))
        group=TicketGroup(name='ticket',description='test',cog=cog)
        i=SimpleNamespace(user=SimpleNamespace(id=2),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})),patch('cogs.tickets.is_winner_high_staff',return_value=False):
            await group.get_command('claim').callback(group,i)
        self.assertIn('Only authorised staff',i.response.send_message.await_args.args[0]);i.response.defer.assert_not_awaited()

class TicketHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_reopen_transitions_are_durable_and_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                tid=await db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)",('1','2','general','3','open',now_iso()))
                await db.execute("UPDATE tickets SET status='closed',closed_by='4',closed_at=? WHERE id=?",(now_iso(),tid))
                await db.execute("UPDATE tickets SET status='open',reopened_by='5',reopened_at=? WHERE id=?",(now_iso(),tid))
                await db.execute("UPDATE tickets SET status='closed',closed_by='6',closed_at=? WHERE id=?",(now_iso(),tid))
                await db.close();await db.init()
                rows=await db.fetchall('SELECT action,actor_id FROM ticket_status_history WHERE ticket_id=? ORDER BY id',(tid,))
                self.assertEqual([(r['action'],r['actor_id']) for r in rows],[('closed','4'),('reopened','5'),('closed','6')])
            finally: await db.close()
    async def test_report_history_requires_authorisation(self):
        ticket={'id':1,'ticket_type':'staff_report'}
        cog=SimpleNamespace(db=SimpleNamespace(fetchall=AsyncMock()),_ticket_or_error=AsyncMock(return_value=(ticket,SimpleNamespace(id=1),SimpleNamespace(id=2))))
        group=TicketGroup(name='ticket',description='test',cog=cog)
        i=SimpleNamespace(user=SimpleNamespace(id=8),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})),patch('cogs.tickets.can_manage_specific_ticket',return_value=False):
            await group.get_command('history').callback(group,i)
        cog.db.fetchall.assert_not_awaited();self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral'])
