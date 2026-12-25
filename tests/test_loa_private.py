import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.database import Database,now_iso
from cogs.loa import LOAGroup,channel_safe

class LOAPrivacy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES(?,?,?,?,?,?,?)',('1','10','2026-12-01','2026-12-04','private reason','pending',now_iso()))
        self.group=LOAGroup(SimpleNamespace(db=self.db))
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    def interaction(self,uid):
        return SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=uid),response=SimpleNamespace(send_message=AsyncMock()))
    async def test_other_member_cannot_view_or_history(self):
        i=self.interaction(20)
        with patch('cogs.loa.manager',AsyncMock(return_value=False)):
            await self.group.get_command('view').callback(self.group,i,1)
            self.assertIn('denied',i.response.send_message.await_args.args[0])
            await self.group.get_command('history').callback(self.group,i,SimpleNamespace(id=10))
            self.assertIn('Only Manager+',i.response.send_message.await_args.args[0])
    async def test_own_record_only_and_ephemeral(self):
        i=self.interaction(10)
        await self.group.get_command('view').callback(self.group,i,1)
        self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral'])
        self.assertIn('private reason',str(i.response.send_message.await_args.kwargs['embed'].to_dict()))
    async def test_rejects_channel_with_public_or_untrusted_role(self):
        role=SimpleNamespace(id=1,permissions=SimpleNamespace(administrator=False))
        other=SimpleNamespace(id=2,permissions=SimpleNamespace(administrator=False))
        g=SimpleNamespace(id=1,me=SimpleNamespace(id=9),owner_id=99,chunked=True,roles=[role,other],members=[],default_role=role,get_role=lambda _:None)
        c=SimpleNamespace(guild=g,permissions_for=lambda x:SimpleNamespace(view_channel=x.id==2))
        with patch('cogs.loa.discord.TextChannel',SimpleNamespace):
            self.assertFalse(await channel_safe(g,c,{'roles':{'manager_role_ids':[]}}))

class ClosingPermission(unittest.IsolatedAsyncioTestCase):
    async def test_creator_can_confirm_close_request_and_other_member_cannot(self):
        from cogs.tickets import CloseRequestView
        ticket={'status':'open','close_due_at':1,'creator_id':'10'}
        cog=SimpleNamespace(_ticket_or_error=AsyncMock(return_value=(ticket,SimpleNamespace(),SimpleNamespace())),close_ticket=AsyncMock(return_value='Ticket closed.'))
        view=CloseRequestView(SimpleNamespace(get_cog=lambda _:cog))
        inter=SimpleNamespace(user=SimpleNamespace(id=10),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        await view.confirm_close.callback(inter)
        cog.close_ticket.assert_awaited_once()
        self.assertEqual(cog.close_ticket.await_args.kwargs['expected_due'],1)
        cog.close_ticket.reset_mock()
        other=SimpleNamespace(user=SimpleNamespace(id=11),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        await view.confirm_close.callback(other)
        cog.close_ticket.assert_not_awaited()
        self.assertIn('Only the member who opened',other.response.send_message.await_args.args[0])

class LOAAccessRules(unittest.IsolatedAsyncioTestCase):
    async def test_staff_admin_and_operator_alone_do_not_get_loa(self):
        from cogs.loa import manager
        from unittest.mock import patch
        import os
        high=SimpleNamespace(id=4,position=2); manager_role=SimpleNamespace(id=5,position=10)
        guild=SimpleNamespace(id=1,owner_id=99,roles=[high,manager_role],get_role=lambda n:{5:manager_role}.get(n))
        user=SimpleNamespace(id=42,roles=[high],guild_permissions=SimpleNamespace(administrator=False))
        i=SimpleNamespace(guild=guild,user=user)
        cfg={'roles':{'manager_role_ids':['5']}}
        with patch('cogs.loa.discord.Member',SimpleNamespace),patch('cogs.loa.load_config',AsyncMock(return_value=cfg)),patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            self.assertFalse(await manager(i,None))
            user.guild_permissions.administrator=True
            self.assertTrue(await manager(i,None))
            user.guild_permissions.administrator=False;user.roles=[manager_role]
            self.assertTrue(await manager(i,None))

class LOAWorkflow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.member=SimpleNamespace(id=10,bot=False,send=AsyncMock())
        self.guild=SimpleNamespace(id=1,get_member=lambda _:self.member)
        self.bot=SimpleNamespace(db=self.db);self.group=LOAGroup(self.bot)
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    def inter(self,uid=10):
        return SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=uid,bot=False),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock(),send_modal=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def test_application_no_config_fails_closed(self):
        i=self.inter()
        with patch('cogs.loa.can_apply',AsyncMock(return_value=True)), patch.object(self.group,'cfg_channel',AsyncMock(return_value=None)):
            await self.group.submit_application(i,'2027-01-01','2027-01-10','private')
        self.assertEqual(await self.db.fetchall('SELECT * FROM loa_applications'),[])
    async def test_submit_review_and_cancel_request(self):
        i=self.inter()
        with patch('cogs.loa.can_apply',AsyncMock(return_value=True)), patch.object(self.group,'cfg_channel',AsyncMock(return_value=object())),patch.object(self.group,'send_review',AsyncMock(return_value=True)),patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await self.group.submit_application(i,'2027-01-01','2027-01-10','private')
            row=await self.db.fetchone('SELECT * FROM loa_applications');self.assertEqual(row['status'],'pending')
            reviewer=self.inter(20)
            await self.group.submit_review(reviewer,row['id'],'approve','ok')
            row=await self.db.fetchone('SELECT * FROM loa_applications');self.assertEqual(row['status'],'approved')
            requester=self.inter();await self.group.submit_request(requester,row['id'],'cancel','Please cancel')
            row=await self.db.fetchone('SELECT * FROM loa_applications');self.assertEqual(row['status'],'cancellation_requested')
            await self.group.submit_review(reviewer,row['id'],'approve','')
            row=await self.db.fetchone('SELECT * FROM loa_applications');self.assertEqual(row['status'],'cancelled')
    async def test_cannot_request_for_someone_else(self):
        await self.db.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES(?,?,?,?,?,?,?)",('1','10','2027-01-01','2027-01-02','private','approved',now_iso()))
        i=self.inter(11)
        await self.group.submit_request(i,1,'cancel','please')
        row=await self.db.fetchone('SELECT * FROM loa_applications');self.assertEqual(row['status'],'approved')
    async def test_review_authorization_rechecked_after_modal_open(self):
        await self.db.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES(?,?,?,?,?,?,?)",('1','10','2027-01-01','2027-01-02','private','pending',now_iso()))
        i=self.inter(20)
        with patch('cogs.loa.manager',AsyncMock(return_value=False)):
            await self.group.submit_review(i,1,'approve','')
        self.assertEqual((await self.db.fetchone('SELECT status FROM loa_applications'))['status'],'pending')
        self.assertIn('Manager+',i.response.send_message.await_args.args[0])
    async def test_modal_collects_private_information(self):
        i=self.inter()
        with patch('cogs.loa.can_apply',AsyncMock(return_value=True)):
            await self.group.get_command('apply').callback(self.group,i)
        modal=i.response.send_modal.await_args.args[0]
        self.assertEqual({item.to_component_dict()['label'] for item in modal.children},{'Start date (YYYY-MM-DD or DD/MM/YYYY)','End date (YYYY-MM-DD or DD/MM/YYYY)','Reason'})

class LOADateValidation(unittest.TestCase):
    def test_only_canonical_iso_dates_are_accepted(self):
        from cogs.loa import parse_date
        self.assertIsNotNone(parse_date('2027-01-05'))
        self.assertIsNone(parse_date('20270105'))
        self.assertIsNone(parse_date('2027-W01-2'))
        self.assertIsNone(parse_date('2027-02-30'))
        self.assertEqual(parse_date('05/01/2027').isoformat(),'2027-01-05')
        self.assertIsNone(parse_date('30/02/2027'))

class LOASubmitAuthorization(unittest.IsolatedAsyncioTestCase):
    async def test_staff_check_repeated_after_modal_and_denies_insertion(self):
        tmp=tempfile.TemporaryDirectory();db=Database(str(Path(tmp.name)/'db'));await db.init()
        try:
            group=LOAGroup(SimpleNamespace(db=db))
            i=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=10,bot=False),response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock()))
            with patch('cogs.loa.can_apply',AsyncMock(side_effect=[True,False])):
                await group.get_command('apply').callback(group,i)
                await group.submit_application(i,'2027-01-01','2027-01-10','private')
            i.response.send_modal.assert_awaited_once()
            self.assertIn('Staff only',i.response.send_message.await_args.args[0])
            self.assertEqual(await db.fetchall('SELECT * FROM loa_applications'),[])
        finally:
            await db.close();tmp.cleanup()
    async def test_role_checks(self):
        from cogs.loa import can_apply
        cfg={'roles':{'staff_team_role_ids':['10'],'high_staff_role_ids':[],'manager_role_ids':[]}}
        guild=SimpleNamespace(id=1,owner_id=99,get_member=lambda _:None,get_role=lambda _:None,roles=[])
        member=SimpleNamespace(id=3,bot=False,guild=guild,roles=[SimpleNamespace(id=10)],guild_permissions=SimpleNamespace(administrator=False))
        inter=SimpleNamespace(guild=guild,user=member)
        with patch('cogs.loa.discord.Member',SimpleNamespace),patch('cogs.loa.load_config',AsyncMock(return_value=cfg)):
            self.assertTrue(await can_apply(inter,None))
            member.roles=[]
            self.assertFalse(await can_apply(inter,None))

class LOADateSubmission(unittest.IsolatedAsyncioTestCase):
    async def test_uk_dates_are_stored_in_iso_and_order_errors_are_specific(self):
        tmp=tempfile.TemporaryDirectory();db=Database(str(Path(tmp.name)/'db'));await db.init()
        try:
            group=LOAGroup(SimpleNamespace(db=db))
            def interaction(): return SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=10,bot=False),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
            with patch('cogs.loa.can_apply',AsyncMock(return_value=True)),patch.object(group,'cfg_channel',AsyncMock(return_value=object())),patch.object(group,'send_review',AsyncMock(return_value=True)):
                i=interaction();await group.submit_application(i,'05/01/2027','12/01/2027','private')
                row=await db.fetchone('SELECT start_date,end_date FROM loa_applications')
                self.assertEqual((row['start_date'],row['end_date']),('2027-01-05','2027-01-12'))
                i=interaction();await group.submit_application(i,'12/01/2027','05/01/2027','private')
                self.assertIn('before the start date',i.response.send_message.await_args.args[0])
                i=interaction();await group.submit_application(i,'bad','05/01/2027','private')
                self.assertIn('valid dates',i.response.send_message.await_args.args[0])
        finally:
            await db.close();tmp.cleanup()

class LOANewFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda _:SimpleNamespace(id=1));self.group=LOAGroup(self.bot)
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_preview_is_private_and_owner_bound(self):
        from cogs.loa import LOAPreview
        i=SimpleNamespace(user=SimpleNamespace(id=10),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.loa.can_apply',AsyncMock(return_value=True)):
            await self.group.preview_application(i,'02/01/2027','03/01/2027','secret')
        kw=i.response.send_message.await_args.kwargs
        self.assertTrue(kw['ephemeral']);self.assertIn('2027-01-02',kw['embed'].description);self.assertNotIn('secret',kw['embed'].description)
        view=kw['view'];self.assertIsInstance(view,LOAPreview)
        other=SimpleNamespace(user=SimpleNamespace(id=11),response=SimpleNamespace(send_message=AsyncMock()))
        await view.submit.callback(other);self.assertIn('Only the applicant',other.response.send_message.await_args.args[0])
        self.assertEqual(await self.db.fetchall('SELECT * FROM loa_applications'),[])
    async def test_reminders_are_deduplicated(self):
        import datetime
        day=(datetime.datetime.now(datetime.timezone.utc).date()+datetime.timedelta(days=3)).isoformat()
        await self.db.execute("INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES(?,?,?,?,?,?,?)",('1','10','2026-01-01',day,'private','approved',now_iso()))
        channel=SimpleNamespace(send=AsyncMock())
        with patch.object(self.group,'notify',AsyncMock(return_value=True)) as notify,patch.object(self.group,'cfg_channel',AsyncMock(return_value=channel)):
            await self.group.send_end_reminders();await self.group.send_end_reminders()
        notify.assert_awaited_once();channel.send.assert_awaited_once()
        self.assertNotIn('private',str(channel.send.await_args.kwargs['embed'].to_dict()))
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM loa_reminders')),2)
