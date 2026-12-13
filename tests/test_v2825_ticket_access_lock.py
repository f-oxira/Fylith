import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database,now_iso
from cogs.tickets import TicketGroup


class Member:
    def __init__(self,id,roles=()):self.id=id;self.roles=list(roles);self.mention=f'<@{id}>'


class AccessLockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.tid=await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES('1','60','general','10','open',?)",(now_iso(),))
        self.guild=SimpleNamespace(id=1);self.channel=SimpleNamespace(id=60,set_permissions=AsyncMock())
        self.user=Member(20);self.staffrole=SimpleNamespace(id=2);self.target=Member(30,[self.staffrole])
        async def get_ticket(guild,ident):return await self.db.fetchone('SELECT * FROM tickets WHERE guild_id=? AND channel_id=?',(str(guild.id),str(ident)))
        ticket=await get_ticket(self.guild,60)
        self.cog=SimpleNamespace(db=self.db,bot=SimpleNamespace(user=Member(99)),_close_locks={},_get_ticket_from_channel=get_ticket,
            _ticket_or_error=AsyncMock(return_value=(ticket,self.guild,self.channel)),winner_ticket_host=AsyncMock(return_value='40'))
        self.group=TicketGroup(name='ticket',description='test',cog=self.cog)
        cfg={'roles':{'staff_team_role_ids':['2'],'high_staff_role_ids':[],'manager_role_ids':[],'ticket_manager_role_ids':[],'ticket_close_role_ids':[]}}
        self.patches=[patch('cogs.tickets.discord.Member',Member),patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)),
                      patch('cogs.tickets.can_manage_specific_ticket',return_value=True),patch('cogs.tickets.manager_plus_roles',return_value=[])]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in self.patches:p.stop()
        await self.db.close();self.tmp.cleanup()
    def interaction(self):return SimpleNamespace(user=self.user,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def test_add_waits_for_lock_and_uses_new_claim_state(self):
        lock=self.cog._close_locks.setdefault(60,asyncio.Lock());await lock.acquire();inter=self.interaction()
        task=asyncio.create_task(self.group.get_command('add').callback(self.group,inter,self.target))
        await asyncio.sleep(0);self.channel.set_permissions.assert_not_awaited()
        await self.db.execute("UPDATE tickets SET staff_id='20' WHERE id=?",(self.tid,));lock.release();await task
        self.assertFalse(self.channel.set_permissions.await_args.kwargs['send_messages'])
        inter.response.defer.assert_awaited_once()
    async def test_remove_rechecks_close_after_wait(self):
        lock=self.cog._close_locks.setdefault(60,asyncio.Lock());await lock.acquire();inter=self.interaction()
        task=asyncio.create_task(self.group.get_command('remove').callback(self.group,inter,self.target))
        await asyncio.sleep(0);await self.db.execute("UPDATE tickets SET status='closed' WHERE id=?",(self.tid,));lock.release();await task
        self.channel.set_permissions.assert_not_awaited();self.assertIn('closed',inter.followup.send.await_args.args[0])
    async def test_paused_refresh_blocks_access_edits(self):
        await self.db.execute("INSERT INTO ticket_category_refresh(ticket_id,guild_id,channel_id,category_id,baseline,state,updated_at) VALUES(?,'1','60','50','{}','paused',0)",(self.tid,))
        for name in ('add','remove'):
            inter=self.interaction();await self.group.get_command(name).callback(self.group,inter,self.target)
            self.assertIn('manager review',inter.followup.send.await_args.args[0])
        self.channel.set_permissions.assert_not_awaited()
    async def test_claimed_pending_refresh_blocks_unclaim_and_close(self):
        from cogs.tickets import Tickets
        await self.db.execute("UPDATE tickets SET staff_id='20',claim_by='20',claim_snapshot='{}' WHERE id=?",(self.tid,))
        await self.db.execute("INSERT INTO ticket_category_refresh(ticket_id,guild_id,channel_id,category_id,baseline,state,updated_at,pending_claim_before) VALUES(?,'1','60','50','{}','paused',0,'{}')",(self.tid,))
        self.cog._ticket_or_error.return_value=(await self.cog._get_ticket_from_channel(self.guild,60),self.guild,self.channel)
        inter=self.interaction();await self.group.get_command('unclaim').callback(self.group,inter)
        self.assertIn('manager review',inter.followup.send.await_args.args[0])
        self.assertEqual((await self.db.fetchone('SELECT staff_id FROM tickets WHERE id=?',(self.tid,)))['staff_id'],'20')
        bot=SimpleNamespace(db=self.db);tickets=Tickets(bot);tickets._get_ticket_from_channel=self.cog._get_ticket_from_channel
        outcome=await tickets.close_ticket(self.guild,self.channel,self.user)
        self.assertIn('manager review',outcome)
        self.assertEqual((await self.db.fetchone('SELECT status FROM tickets WHERE id=?',(self.tid,)))['status'],'open')
    async def test_winner_host_cannot_be_removed(self):
        await self.db.execute("UPDATE tickets SET ticket_type='winner' WHERE id=?",(self.tid,))
        self.cog._ticket_or_error.return_value=(await self.cog._get_ticket_from_channel(self.guild,60),self.guild,self.channel)
        inter=self.interaction();await self.group.get_command('remove').callback(self.group,inter,Member(40))
        self.assertIn('giveaway host',inter.followup.send.await_args.args[0]);self.channel.set_permissions.assert_not_awaited()
