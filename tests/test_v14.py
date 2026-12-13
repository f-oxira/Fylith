import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from core.database import Database, now_iso
from cogs.admin_activity import AdminGroup

class V14Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()
    async def test_isolation_adjustment_reset_and_snapshots(self):
        async def ticket(g,c):
            n=await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)',(g,c,'general','10','open',now_iso()))
            await self.db.execute("UPDATE tickets SET status='closed',closed_by='20' WHERE id=?",(n,)); return n
        one=await ticket('1','101');two=await ticket('2','102')
        await self.db.adjust_staff_activity('1','20','40','tickets',2,'99')
        await self.db.adjust_staff_activity('1','20','40','giveaways',3,'99')
        r1=next(x for x in await self.db.staff_activity('1','99') if x['user_id']=='20')
        r2=next(x for x in await self.db.staff_activity('2','99') if x['user_id']=='20')
        self.assertEqual((r1['total_tickets'],r1['weekly_tickets'],r1['total_giveaways']), (3,3,3))
        self.assertEqual((r2['total_tickets'],r2['weekly_tickets'],r2['total_giveaways']), (1,1,0))
        self.assertEqual((await self.db.ticket_action_stats('1',one,'closed'))['total'],1)
        three=await ticket('1','103')
        self.assertEqual((await self.db.ticket_action_stats('1',three,'closed'))['total'],4)
        await self.db.adjust_staff_activity('1','20','40','tickets',-1,'99')
        self.assertEqual((await self.db.ticket_action_stats('1',three,'closed'))['total'],4)
        with self.assertRaises(ValueError): await self.db.adjust_staff_activity('1','20','40','giveaways',-4,'99')
        await self.db.reset_staff_weekly('1')
        r1=next(x for x in await self.db.staff_activity('1','99') if x['user_id']=='20')
        self.assertEqual((r1['total_tickets'],r1['weekly_tickets'],r1['total_giveaways'],r1['weekly_giveaways']), (3,0,3,0))
        r2=next(x for x in await self.db.staff_activity('2','99') if x['user_id']=='20')
        self.assertEqual(r2['weekly_tickets'],1)
        with self.assertRaises(ValueError): await self.db.adjust_staff_activity('1','20','40','tickets',-1,'99')
        await self.db.adjust_staff_activity('1','20','40','tickets',1,'99')
        four=await ticket('1','104')
        self.assertEqual((await self.db.ticket_action_stats('1',four,'closed'))['weekly'],2)
        audit=await self.db.fetchall('SELECT * FROM staff_adjustment_audit WHERE guild_id=?',('1',))
        self.assertEqual(len(audit),4)
    async def test_admin_command_groups(self):
        g=AdminGroup(SimpleNamespace())
        for name in ('add','remove'):
            self.assertEqual({x.name for x in g.get_command(name).commands},{'tickets','gw'})
