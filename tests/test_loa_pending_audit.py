import asyncio
import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_iso
from cogs.loa import LOAGroup
from cogs.loa_effects import LOAEffects
from tests.test_loa_effects import FakeMember
from tests.test_loa_decisions import FakeChannel

class PendingExtensionAudit(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.normal=SimpleNamespace(id=50);self.pending=SimpleNamespace(id=51);self.member=FakeMember()
        self.roles={50:self.normal,51:self.pending}
        self.guild=SimpleNamespace(id=1,get_member=lambda uid:self.member,fetch_member=AsyncMock(return_value=self.member),get_role=lambda rid:self.roles.get(rid))
        self.board=FakeChannel(200);self.bot=SimpleNamespace(db=self.db,get_guild=lambda gid:self.guild,runtime=SimpleNamespace(emergency=False))
        self.group=LOAGroup(self.bot);self.group.decision_channel=AsyncMock(return_value=self.board);self.group.send_review=AsyncMock(return_value=True);self.group.notify=AsyncMock(return_value=True)
        self.fx=LOAEffects(self.bot);self.bot.get_cog=lambda name:self.fx if name=='LOAEffects' else None;self.bot.tree=SimpleNamespace(get_command=lambda name:self.group)
        await self.db.execute('INSERT INTO loa_role_config VALUES(?,?,?)',('1','50','hash'))
        await self.db.execute('INSERT INTO loa_pending_role_config VALUES(?,?)',('1','51'))
        self.today=datetime.datetime.now(datetime.timezone.utc).date()
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    def interaction(self,uid=10):return SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=uid,bot=False),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def app(self,end=None,status='approved',uid='10'):
        return await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',('1',uid,(self.today-datetime.timedelta(days=1)).isoformat(),(end or self.today).isoformat(),'private',status,now_iso(),now_iso()))
    async def reconcile(self,day=None):
        with patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.fx.reconcile((day or self.today).isoformat())
    async def request(self,rid):
        with patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.submit_request(self.interaction(),rid,'extend','Need a little longer')
    async def test_full_pending_extension_approved_after_original_end(self):
        rid=await self.app();await self.reconcile();self.assertEqual(self.member.nick,'Alex [LOA]');self.assertIn(self.normal,self.member.roles)
        await self.request(rid)
        self.assertEqual(self.member.nick,'Alex [PENDING]');self.assertIn(self.normal,self.member.roles);self.assertIn(self.pending,self.member.roles)
        self.assertEqual(len(self.board.messages),0)
        await self.reconcile(self.today+datetime.timedelta(days=1))
        self.assertNotIn(self.normal,self.member.roles);self.assertIn(self.pending,self.member.roles);self.assertEqual(self.member.nick,'Alex [PENDING]')
        self.assertEqual((await self.db.fetchone('SELECT status FROM loa_applications WHERE id=?',(rid,)))['status'],'extension_requested')
        with patch('cogs.loa.manager',AsyncMock(return_value=True)), patch('cogs.loa_effects.loa_role_policy',return_value=False):
            await self.group.submit_extension(self.interaction(99),rid,(self.today+datetime.timedelta(days=4)).isoformat(),'private manager comment')
        self.assertIn(self.normal,self.member.roles);self.assertNotIn(self.pending,self.member.roles);self.assertEqual(self.member.nick,'Alex [LOA]')
        self.assertEqual(len(self.board.messages),1);self.assertNotIn('private manager comment',str(list(self.board.messages.values())[0].sent_kwargs['embed'].to_dict()));self.assertIn('Extension approved',str(list(self.board.messages.values())[0].sent_kwargs['embed'].to_dict()))
        await self.reconcile(self.today+datetime.timedelta(days=5))
        self.assertEqual(self.member.roles,[]);self.assertIsNone(self.member.nick)
    async def test_deny_extension_after_end_cleans_all_and_posts_ended(self):
        rid=await self.app(end=self.today-datetime.timedelta(days=1),status='extension_requested')
        await self.reconcile();self.assertIn(self.pending,self.member.roles);self.assertNotIn(self.normal,self.member.roles);self.assertEqual(self.member.nick,'Alex [PENDING]')
        with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.submit_review(self.interaction(99),rid,'deny','private comment')
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,));self.assertEqual(row['status'],'ended');self.assertEqual(row['end_cause'],'extension_denied')
        self.assertEqual(self.member.roles,[]);self.assertIsNone(self.member.nick);self.assertEqual(len(self.board.messages),1)
        self.assertNotIn('private comment',str(list(self.board.messages.values())[0].sent_kwargs['embed'].to_dict()))
    async def test_deny_before_end_restores_loa_not_pending(self):
        rid=await self.app(end=self.today+datetime.timedelta(days=1));await self.reconcile();await self.request(rid)
        with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.submit_review(self.interaction(99),rid,'deny','')
        self.assertIn(self.normal,self.member.roles);self.assertNotIn(self.pending,self.member.roles);self.assertEqual(self.member.nick,'Alex [LOA]')
        self.assertIn('Extension denied',str(list(self.board.messages.values())[0].sent_kwargs['embed'].to_dict()))
    async def test_end_expired_pending_request(self):
        rid=await self.app(end=self.today-datetime.timedelta(days=1),status='extension_requested');await self.reconcile()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.get_command('end').callback(self.group,self.interaction(99),self.member,'')
        self.assertEqual((await self.db.fetchone('SELECT status FROM loa_applications WHERE id=?',(rid,)))['status'],'ended')
        self.assertEqual(self.member.roles,[]);self.assertIsNone(self.member.nick);self.assertEqual(len(self.board.messages),1)
    async def test_pending_nickname_change_preserves_later_edit(self):
        rid=await self.app();await self.reconcile();await self.request(rid);self.member.nick='Alexandra [PENDING]'
        with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.submit_review(self.interaction(99),rid,'deny','')
        self.assertEqual(self.member.nick,'Alexandra [LOA]')
        await self.reconcile(self.today+datetime.timedelta(days=1));self.assertEqual(self.member.nick,'Alexandra')
    async def test_missing_pending_role_then_configured_recovers(self):
        await self.db.execute('DELETE FROM loa_pending_role_config');rid=await self.app(status='extension_requested');await self.reconcile()
        pending=await self.db.fetchone('SELECT * FROM loa_pending_effects');self.assertIn('No pending',pending['last_error']);self.assertEqual(self.member.nick,'Alex [PENDING]')
        await self.db.execute('INSERT INTO loa_pending_role_config VALUES(?,?)',('1','51'));await self.reconcile()
        self.assertIn(self.pending,self.member.roles);self.assertIsNone((await self.db.fetchone('SELECT * FROM loa_pending_effects'))['last_error'])
    async def test_existing_duplicates_keep_newest_dm_and_board_once(self):
        await self.db.execute('DROP INDEX idx_loa_one_open');first=await self.app();last=await self.app(end=self.today+datetime.timedelta(days=2));await self.db.execute("DELETE FROM schema_migrations WHERE name='loa_repair_v1'");self.db._migrate_loa_repair();await self.reconcile()
        a=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(first,));b=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(last,))
        self.assertEqual((a['status'],a['end_cause']),('ended','duplicate'));self.assertEqual(b['status'],'approved')
        self.assertEqual(self.group.notify.await_count,1);self.assertIn(str(first),self.group.notify.await_args.args[2]);self.assertEqual(len(self.board.messages),1)
        await self.reconcile();self.assertEqual(self.group.notify.await_count,1);self.assertEqual(len(self.board.messages),1)
    async def test_one_open_application_is_atomic(self):
        result=await asyncio.gather(*(self.db.insert_loa_if_available(1,10,'2028-01-01','2028-01-03','reason') for _ in range(12)))
        self.assertEqual(sum(r is not None for r in result),1)
        await self.db.execute("UPDATE loa_applications SET status='denied'")
        self.assertIsNotNone(await self.db.insert_loa_if_available(1,10,'2028-01-01','2028-01-03','reason'))
    async def test_pending_role_permission_failure_is_recorded_and_retried(self):
        response=SimpleNamespace(status=403,reason='Forbidden',headers={})
        old=self.member.add_roles.side_effect
        async def add(role,reason=None):
            if role==self.pending:raise discord.Forbidden(response,'no')
            await old(role,reason)
        self.member.add_roles.side_effect=add
        await self.app(status='extension_requested');await self.reconcile()
        self.assertIn('Could not add',(await self.db.fetchone('SELECT last_error FROM loa_pending_effects'))['last_error'])
        self.member.add_roles.side_effect=old;await self.reconcile();self.assertIn(self.pending,self.member.roles)
        self.assertIsNone((await self.db.fetchone('SELECT last_error FROM loa_pending_effects'))['last_error'])
    async def test_preexisting_normal_role_removed_after_pending_expiry(self):
        self.member.roles=[self.normal];self.member.nick='Alex [LOA]'
        rid=await self.app();await self.reconcile();await self.request(rid)
        await self.reconcile(self.today+datetime.timedelta(days=1))
        self.assertNotIn(self.normal,self.member.roles);self.assertIn(self.pending,self.member.roles);self.assertEqual(self.member.nick,'Alex [PENDING]')
    async def test_regular_role_configured_late_recovers_without_reset(self):
        await self.db.execute('DELETE FROM loa_role_config');await self.app();await self.reconcile()
        self.assertEqual(self.member.nick,'Alex [LOA]');self.assertEqual(self.member.roles,[])
        await self.db.execute('INSERT INTO loa_role_config VALUES(?,?,?)',('1','50','hash'));await self.reconcile()
        self.assertIn(self.normal,self.member.roles);self.assertIsNone((await self.db.fetchone('SELECT last_error FROM loa_effects'))['last_error'])
    async def test_decision_queue_retry_preserves_original_snapshot_and_privacy(self):
        rid=await self.app(status='pending');self.group.decision_channel.return_value=None
        with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.submit_review(self.interaction(99),rid,'approve','sensitive review comment')
        self.assertEqual(len(self.board.messages),0)
        event=await self.db.fetchone('SELECT * FROM loa_decision_outbox WHERE application_id=?',(rid,));self.assertIsNone(event['sent_at'])
        self.group.decision_channel.return_value=self.board;await self.reconcile()
        self.assertEqual(len(self.board.messages),1)
        self.assertNotIn('sensitive review comment',str(list(self.board.messages.values())[0].sent_kwargs['embed'].to_dict()))
        await self.reconcile();self.assertEqual(len(self.board.messages),1)
    async def test_lost_change_response_does_not_get_stuck_uncertain(self):
        await self.app()
        await self.db.execute("INSERT INTO loa_effects(guild_id,user_id,role_id,role_state,nick_state,base_nick) VALUES('1','10','50','pending','pending',?)",('{"nick":null,"tagged":"Alex [LOA]"}',))
        self.member.roles=[self.normal];self.member.nick='Alex [LOA]'
        await self.reconcile()
        row=await self.db.fetchone('SELECT * FROM loa_effects')
        self.assertEqual((row['role_state'],row['nick_state']),('owned','owned'));self.assertIsNone(row['last_error'])
    async def test_duplicate_dm_failure_retried(self):
        await self.db.execute('DROP INDEX idx_loa_one_open');await self.app();await self.app(end=self.today+datetime.timedelta(days=1));await self.db.execute("DELETE FROM schema_migrations WHERE name='loa_repair_v1'");self.db._migrate_loa_repair()
        self.group.notify.return_value=False;await self.reconcile()
        self.assertEqual(self.group.notify.await_count,1)
        self.group.notify.return_value=True;await self.reconcile()
        self.assertEqual(self.group.notify.await_count,2);await self.reconcile();self.assertEqual(self.group.notify.await_count,2)
    async def test_pending_role_is_removed_after_request_decision_even_if_preexisting(self):
        self.member.roles=[self.pending];rid=await self.app(status='extension_requested');await self.reconcile()
        self.assertIn(self.pending,self.member.roles)
        with patch('cogs.loa.manager',AsyncMock(return_value=True)),patch('cogs.loa_effects.loa_role_policy',return_value=False):await self.group.submit_review(self.interaction(99),rid,'deny','')
        self.assertNotIn(self.pending,self.member.roles)

class LOAConfigurationAudit(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        class Role:
            def __init__(self,rid,pos):self.id=rid;self.position=pos;self.managed=False;self.permissions=SimpleNamespace(value=0)
            def __ge__(self,other):return self.position>=other.position
        self.Role=Role;self.top=Role(90,9);self.normal=Role(50,2);self.pending=Role(51,3)
        self.me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True),top_role=self.top)
        self.guild=SimpleNamespace(id=1,owner_id=99,me=self.me,default_role=Role(1,0),channels=[])
        self.user=SimpleNamespace(id=10,guild_permissions=SimpleNamespace(manage_roles=True,administrator=False),top_role=self.top)
        self.group=LOAGroup(SimpleNamespace(db=self.db))
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    def inter(self):return SimpleNamespace(guild=self.guild,user=self.user,response=SimpleNamespace(send_message=AsyncMock()))
    async def test_pending_role_permission_and_distinct_role_checks(self):
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            i=self.inter();await self.group.get_command('role').callback(self.group,i,self.normal,False)
            i=self.inter();await self.group.get_command('pending-role').callback(self.group,i,self.normal,False)
            self.assertIn('different roles',i.response.send_message.await_args.args[0])
            self.user.guild_permissions.manage_roles=False
            i=self.inter();await self.group.get_command('pending-role').callback(self.group,i,self.pending,False)
            self.assertIn('Manage Roles',i.response.send_message.await_args.args[0]);self.user.guild_permissions.manage_roles=True
            i=self.inter();await self.group.get_command('pending-role').callback(self.group,i,self.pending,False)
            self.assertEqual((await self.db.fetchone('SELECT role_id FROM loa_pending_role_config'))['role_id'],'51')
            i=self.inter();await self.group.get_command('role').callback(self.group,i,self.pending,False)
            self.assertIn('different roles',i.response.send_message.await_args.args[0])
    async def test_privileged_pending_role_requires_admin_confirmation(self):
        self.pending.permissions.value=1
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            i=self.inter();await self.group.get_command('pending-role').callback(self.group,i,self.pending,False)
            self.assertIn('administrator',i.response.send_message.await_args.args[0]);self.assertIsNone(await self.db.fetchone('SELECT * FROM loa_pending_role_config'))
            self.user.guild_permissions.administrator=True
            i=self.inter();await self.group.get_command('pending-role').callback(self.group,i,self.pending,True)
            self.assertIsNotNone(await self.db.fetchone('SELECT * FROM loa_pending_role_config'))
    async def test_operator_alone_is_not_staff_for_application(self):
        import os
        from cogs.loa import can_apply
        self.user.bot=False;self.user.roles=[];self.user.guild=self.guild
        self.guild.roles=[];self.guild.get_role=lambda _:None
        cfg={'roles':{'staff_team_role_ids':[],'high_staff_role_ids':[],'manager_role_ids':[]}}
        with patch('cogs.loa.discord.Member',SimpleNamespace),patch('cogs.loa.load_config',AsyncMock(return_value=cfg)),patch.dict(os.environ,{'BOT_OPERATOR_IDS':'10'}):
            self.assertFalse(await can_apply(self.inter(),self.db))
    async def test_board_requires_current_staff_effective_access(self):
        from cogs.loa import staff_channel_safe
        class Channel:pass
        default=SimpleNamespace(id=1);staffrole=SimpleNamespace(id=2,position=1);staff=SimpleNamespace(id=3,bot=False,roles=[staffrole])
        me=SimpleNamespace(id=9);guild=SimpleNamespace(id=1,owner_id=99,me=me,default_role=default,roles=[staffrole],members=[staff],chunked=True,get_role=lambda rid:staffrole if rid==2 else None)
        c=Channel();c.guild=guild
        flags={id(default):SimpleNamespace(view_channel=False),id(staffrole):SimpleNamespace(view_channel=True),id(me):SimpleNamespace(view_channel=True,send_messages=True,embed_links=True),id(staff):SimpleNamespace(view_channel=False)}
        c.permissions_for=lambda who:flags[id(who)]
        cfg={'roles':{'staff_team_role_ids':['2'],'high_staff_role_ids':[],'manager_role_ids':[],'ticket_manager_role_ids':[]}}
        with patch('cogs.loa.discord.TextChannel',Channel):
            self.assertFalse(await staff_channel_safe(guild,c,cfg))
            flags[id(staff)].view_channel=True;self.assertTrue(await staff_channel_safe(guild,c,cfg))
    async def test_private_review_edit_removes_reason_if_channel_no_longer_safe(self):
        from tests.test_loa_decisions import FakeMessage
        message=FakeMessage(123);channel=SimpleNamespace(id=100,fetch_message=AsyncMock(return_value=message))
        self.guild.get_channel=lambda _:channel
        rid=await self.db.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,review_channel_id,review_message_id) VALUES(?,?,?,?,?,?,?,?,?)",('1','10','2028-01-01','2028-01-02','secret reason','approved',now_iso(),'100','123'))
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,));self.group.cfg_channel=AsyncMock(return_value=None)
        self.assertTrue(await self.group.update_review_message(self.guild,row))
        self.assertNotIn('secret reason',str(message.edit.await_args.kwargs['embed'].to_dict()))

class LOAMigrationAudit(unittest.IsolatedAsyncioTestCase):
    async def test_existing_loa_database_is_migrated_without_data_loss(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'db');c=sqlite3.connect(path)
            c.execute('CREATE TABLE loa_applications (id INTEGER PRIMARY KEY AUTOINCREMENT,guild_id TEXT NOT NULL,user_id TEXT NOT NULL,start_date TEXT NOT NULL,end_date TEXT NOT NULL,reason TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,reviewer_id TEXT,review_comment TEXT,reviewed_at TEXT,request_note TEXT)')
            c.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES('1','10','2028-01-01','2028-01-10','private','approved','old','reviewed')")
            c.commit();c.close()
            db=Database(path);await db.init()
            try:
                row=await db.fetchone('SELECT * FROM loa_applications');self.assertEqual(row['status'],'approved');self.assertEqual(row['reason'],'private');self.assertIsNone(row['end_cause']);self.assertIsNone(row['duplicate_dm_sent_at'])
                self.assertEqual(await db.fetchall('SELECT * FROM loa_pending_role_config'),[])
            finally:await db.close()

class LOAReviewRetryAudit(unittest.IsolatedAsyncioTestCase):
    async def test_failed_review_delivery_retries_without_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                rid=await db.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES('1','10','2028-01-01','2028-01-05','private','pending',?)",(now_iso(),))
                guild=SimpleNamespace(id=1);bot=SimpleNamespace(db=db,get_guild=lambda _:guild,add_view=lambda *a,**k:None)
                group=LOAGroup(bot);channel=FakeChannel(300);group.cfg_channel=AsyncMock(return_value=channel)
                response=SimpleNamespace(status=403,reason='Forbidden',headers={})
                channel.send.side_effect=discord.Forbidden(response,'no')
                await group.deliver_pending_reviews()
                self.assertIsNone((await db.fetchone('SELECT review_message_id FROM loa_applications WHERE id=?',(rid,)))['review_message_id'])
                channel.send.side_effect=channel._send
                await group.deliver_pending_reviews();await group.deliver_pending_reviews()
                row=await db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,))
                self.assertIsNotNone(row['review_message_id']);self.assertEqual(len(channel.messages),1)
                self.assertEqual(len(channel.messages[int(row['review_message_id'])].sent_kwargs['view'].children),2)
            finally:await db.close()
