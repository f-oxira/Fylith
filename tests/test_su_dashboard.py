import os,tempfile,unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock,patch
from core.database import Database
from core.runtime_control import RuntimeControl
from cogs.operator_dashboard import Dashboard,page

class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.bot=SimpleNamespace(db=self.db,runtime=RuntimeControl(self.tmp.name),guilds=[],cogs={},latency=0.05,is_ready=lambda:True)
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_owner_and_allowlist_checked(self):
        v=Dashboard(self.bot,42);i=SimpleNamespace(user=SimpleNamespace(id=43),response=SimpleNamespace(send_message=AsyncMock()))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42,43'}):
            self.assertFalse(await v.interaction_check(i));i.user.id=42;self.assertTrue(await v.interaction_check(i))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'43'}):self.assertFalse(await v.interaction_check(i))
    async def test_maintenance_requires_confirmation(self):
        v=Dashboard(self.bot,42,'maintenance')
        response=SimpleNamespace(edit_message=AsyncMock(),defer=AsyncMock(),send_message=AsyncMock(),is_done=lambda:False)
        i=SimpleNamespace(response=response,user=SimpleNamespace(id=42),edit_original_response=AsyncMock())
        await v.toggle.callback(i);self.assertFalse(self.bot.runtime.maintenance)
        await v.confirm.callback(i);self.assertTrue(self.bot.runtime.maintenance)
        self.assertEqual([r['result'] for r in await self.db.fetchall("SELECT result FROM su_audit WHERE action='maintenance' ORDER BY id")],['completed'])
        r=RuntimeControl(self.tmp.name);r.load();self.assertTrue(r.maintenance)
    async def test_servers_page_is_clamped(self):
        self.bot.guilds=[SimpleNamespace(name=f'Server {i}',id=i,member_count=4,owner_id=55) for i in range(22)]
        e,index=await page(self.bot,'servers',9)
        self.assertEqual(index,2);self.assertIn('Page 3/3',e.footer.text)

class DiagnosticPrivacy(unittest.IsolatedAsyncioTestCase):
    async def test_logs_never_expose_message_or_exception(self):
        import logging
        from cogs.operator_monitor import SafeLogBuffer
        h=SafeLogBuffer()
        secret='secret-password-token-123'
        record=logging.LogRecord('unknown.'+secret,logging.ERROR,'x.py',1,'secret %s',(secret,),None)
        h.emit(record)
        self.assertNotIn(secret,str(list(h.entries)))
    async def test_diagnostics_is_resilient_and_reports_failure(self):
        from cogs.operator_dashboard import page
        bot=SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(side_effect=RuntimeError())),cogs={},guilds=[],runtime=SimpleNamespace(maintenance=False,emergency=False),http=SimpleNamespace(get_gateway=AsyncMock(side_effect=RuntimeError())))
        e,_=await page(bot,'diagnostics');self.assertIn('FAIL',e.description);self.assertIn('WARNING',e.description)

class ReloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.bot=SimpleNamespace(db=self.db,extensions={'custom.example':object(),'cogs.tickets':object()},reload_extension=AsyncMock(),runtime=RuntimeControl(self.tmp.name),guilds=[],cogs={})
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_requires_opt_in_and_never_critical(self):
        from cogs.operator_dashboard import reloadable_extensions
        with patch.dict(os.environ,{'SU_RELOADABLE_EXTENSIONS':'custom.example,cogs.tickets'}):
            self.assertEqual(reloadable_extensions(self.bot),['custom.example'])
    async def test_confirmation_success_and_failure_are_audited(self):
        response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock(),is_done=lambda:False)
        i=SimpleNamespace(user=SimpleNamespace(id=42),response=response,edit_original_response=AsyncMock())
        with patch.dict(os.environ,{'SU_RELOADABLE_EXTENSIONS':'custom.example'}):
            v=Dashboard(self.bot,42,'cogs');v.reload_pending='custom.example'
            await v.confirm.callback(i);self.bot.reload_extension.assert_awaited_once_with('custom.example')
            self.bot.reload_extension=AsyncMock(side_effect=RuntimeError('secret'))
            v.reload_pending='custom.example';await v.confirm.callback(i)
            rows=await self.db.fetchall("SELECT result FROM su_audit WHERE action='reload' ORDER BY id")
            self.assertEqual([r['result'] for r in rows],['completed','failed'])
            self.assertNotIn('secret',str(i.edit_original_response.await_args.kwargs['embed'].to_dict()))
    async def test_dismiss_works_even_if_database_unavailable(self):
        v=Dashboard(SimpleNamespace(db=SimpleNamespace(execute=AsyncMock(side_effect=RuntimeError()))),42)
        i=SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()),delete_original_response=AsyncMock())
        await v.dismiss.callback(i)
        self.assertEqual(v.children,[])
        i.delete_original_response.assert_awaited_once()

class PrivateResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_operator_response_details_only_in_dm(self):
        from cogs.operator_view import su_reply
        author=SimpleNamespace(id=42,send=AsyncMock())
        channel=SimpleNamespace(send=AsyncMock())
        m=SimpleNamespace(author=author,guild=SimpleNamespace(id=1),channel=channel)
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            await su_reply(m,'sensitive details')
        self.assertIn('sensitive details',author.send.await_args.kwargs['embed'].description)
        self.assertNotIn('sensitive details',channel.send.await_args.kwargs['embed'].description)
        self.assertTrue(author.send.await_args.kwargs['view'].children)
    async def test_dm_success_and_forbidden_ack_do_not_report_dm_failure_or_retry(self):
        import discord
        from cogs.operator_view import su_reply
        error=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden'), 'missing permission')
        dm=SimpleNamespace();author=SimpleNamespace(id=42,send=AsyncMock(return_value=dm))
        channel=SimpleNamespace(send=AsyncMock(side_effect=error))
        class PrefixMessage:
            guild=SimpleNamespace(id=1)
            @property
            def interaction(self):raise AssertionError('deprecated message interaction property accessed')
        m=PrefixMessage();m.author=author;m.channel=channel
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
            self.assertIs(await su_reply(m,'private'),dm)
        author.send.assert_awaited_once();channel.send.assert_awaited_once()
        self.assertEqual(channel.send.await_args.kwargs['embed'].description,'Sent you a private response.')
    async def test_dm_and_channel_failure_do_not_raise_or_expose_details(self):
        import discord
        from cogs.operator_view import su_reply
        error=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden'), 'missing permission')
        author=SimpleNamespace(id=42,send=AsyncMock(side_effect=error));channel=SimpleNamespace(send=AsyncMock(side_effect=error))
        msg=SimpleNamespace(author=author,guild=SimpleNamespace(id=1),channel=channel)
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):self.assertIsNone(await su_reply(msg,'private data'))
        author.send.assert_awaited_once();channel.send.assert_awaited_once()
        self.assertNotIn('private data',channel.send.await_args.kwargs['embed'].description)
    async def test_dismiss_removes_controls_and_timeout_removes_controls(self):
        from cogs.operator_view import OperatorDismiss
        view=OperatorDismiss(42);i=SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()),delete_original_response=AsyncMock())
        await view.dismiss.callback(i)
        self.assertEqual(view.children,[]);i.delete_original_response.assert_awaited_once()
        view=OperatorDismiss(42);view.message=SimpleNamespace(edit=AsyncMock())
        await view.on_timeout();self.assertEqual(view.children,[]);view.message.edit.assert_awaited_once()

class ShutdownAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_record_can_be_finished_after_database_close(self):
        from cogs.operator_audit import begin,finish_after_close
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'db'));await db.init()
            audit_id=await begin(SimpleNamespace(db=db),42,'shutdown')
            await db.close();finish_after_close(db.path,audit_id,'completed');await db.init()
            row=await db.fetchone('SELECT result FROM su_audit WHERE id=?',(audit_id,))
            self.assertEqual(row['result'],'completed');await db.close()

class OpenDashboardAuditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.bot=SimpleNamespace(db=self.db,guilds=[],cogs={},latency=0.01,is_ready=lambda:True,runtime=RuntimeControl(self.tmp.name))
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_dm_success_missing_channel_permission_is_not_failed(self):
        import discord
        from cogs.operator_dashboard import open_dashboard
        error=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden'),'missing permission')
        author=SimpleNamespace(id=42,send=AsyncMock(return_value=SimpleNamespace()))
        msg=SimpleNamespace(author=author,guild=SimpleNamespace(id=1),channel=SimpleNamespace(send=AsyncMock(side_effect=error)))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):await open_dashboard(self.bot,msg,'status')
        self.assertEqual((await self.db.fetchone("SELECT result FROM su_audit WHERE action='open status'"))['result'],'completed')
        self.assertEqual(msg.channel.send.await_count,1)
    async def test_dm_and_channel_failure_is_audited_without_crash(self):
        import discord
        from cogs.operator_dashboard import open_dashboard
        error=discord.Forbidden(SimpleNamespace(status=403,reason='Forbidden'),'missing permission')
        author=SimpleNamespace(id=42,send=AsyncMock(side_effect=error))
        msg=SimpleNamespace(author=author,guild=SimpleNamespace(id=1),channel=SimpleNamespace(send=AsyncMock(side_effect=error)))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):await open_dashboard(self.bot,msg,'status')
        self.assertEqual((await self.db.fetchone("SELECT result FROM su_audit WHERE action='open status'"))['result'],'failed')
        self.assertEqual(msg.channel.send.await_count,1)
    async def test_dm_failure_is_audited_as_failed(self):
        import discord
        from cogs.operator_dashboard import open_dashboard
        error=discord.HTTPException(SimpleNamespace(status=403,reason='Forbidden'),'no DM')
        author=SimpleNamespace(id=42,send=AsyncMock(side_effect=error))
        msg=SimpleNamespace(author=author,guild=SimpleNamespace(id=1),channel=SimpleNamespace(send=AsyncMock()))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}): await open_dashboard(self.bot,msg,'status')
        row=await self.db.fetchone("SELECT result FROM su_audit WHERE action='open status'")
        self.assertEqual(row['result'],'failed');self.assertTrue(msg.channel.send.await_args.kwargs['view'].children)

class SURevocationTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_rechecks_operator_and_owner(self):
        from cogs.operator_dashboard import Dashboard
        import os
        view=Dashboard(SimpleNamespace(extensions={}),42)
        i=SimpleNamespace(user=SimpleNamespace(id=42),response=SimpleNamespace(send_message=AsyncMock()))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'99'}):
            self.assertFalse(await view.interaction_check(i))
        self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral'])
        self.assertTrue(i.response.send_message.await_args.kwargs['view'].children)
