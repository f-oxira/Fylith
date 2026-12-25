import tempfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock
from bot import Bot
from core.database import Database
from core.storage import LocalStorage

class OfflineStartup(unittest.IsolatedAsyncioTestCase):
    async def test_all_cogs_and_slash_groups_register(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot=Bot();bot.db=Database(str(Path(tmp)/'bot.sqlite3'));bot.storage=LocalStorage(tmp)
            bot.tree.sync=AsyncMock(return_value=[]);bot.refresh_panels=AsyncMock()
            async with bot:
                await bot.setup_hook()
                for name in ('ticket','tickets','reopen','gw','config','staff','weekly','loa','closerequest','su','reactionrole','health','announce','private-strikes','ticket-assistance','test-tickets','ticket-refresh','winner-deadline','active-ticket-role','staff-onboarding','notebook','ping-protection','staffstatsme','mute','unmute','warn','kick','ban','purge','modcase','modconfig','fylith'):
                    self.assertIsNotNone(bot.tree.get_command(name),name)
                config=bot.tree.get_command('config')
                self.assertIn('view',{command.name for command in config.commands})
                self.assertIn('check',{command.name for command in config.commands})
                bot.tree.sync.assert_awaited_once_with()
                for name in ('mute','unmute','warn','kick','ban','purge'):
                    self.assertIsNotNone(bot.get_command(name),name)
                ban_options={x['name'] for x in bot.tree.get_command('ban').to_dict(bot.tree)['options']}
                self.assertEqual(ban_options,{'member','reason'})
                modconfig=bot.tree.get_command('modconfig').to_dict(bot.tree)
                self.assertEqual({x['name'] for x in modconfig['options']},{'menu','role','log-channel','status','pending','history'})
                onboarding=bot.tree.get_command('staff-onboarding').to_dict(bot.tree)
                self.assertTrue({'setup','edit','edit-all','task-add','task-check','progress','queue'} <= {x['name'] for x in onboarding['options']})
                alias=bot.tree.get_command('onboarding').to_dict(bot.tree)
                self.assertEqual({x['name'] for x in onboarding['options']},{x['name'] for x in alias['options']})
                strikes=bot.tree.get_command('strikes').to_dict(bot.tree)
                self.assertIn('alert-role',{x['name'] for x in strikes['options']})
                refresh=bot.tree.get_command('ticket-refresh').to_dict(bot.tree)
                self.assertEqual({x['name'] for x in refresh['options']},{'configure','status','adopt','resolve-claim'})
                deadline=bot.tree.get_command('winner-deadline').to_dict(bot.tree)
                self.assertTrue({'resolve-archive','pause-archive'} <= {x['name'] for x in deadline['options']})
                self.assertEqual(await bot.db.fetchall('SELECT * FROM ticket_category_refresh_settings'),[])
                self.assertIsNotNone(bot.get_cog('CategoryRefreshCog'))
                reopen=bot.tree.get_command('reopen').to_dict(bot.tree)
                ticket_cmd={x['name']:x for x in reopen['options']}['ticket']
                self.assertIn('ticket_id',{x['name'] for x in ticket_cmd['options']})
                notebook=bot.tree.get_command('notebook').to_dict(bot.tree)
                guidechannel={x['name']:x for x in notebook['options']}['guidechannel']
                self.assertEqual({x['name'] for x in guidechannel['options']},{'channel'})
                staff=bot.tree.get_command('staff').to_dict(bot.tree)
                lb={x['name']:x for x in staff['options']}['lb']
                self.assertTrue({'tickets','gw','weekly','total'} <= {x['name'] for x in lb['options']})
                loa=bot.tree.get_command('loa').to_dict(bot.tree)
                opts={x['name']:x for x in loa['options']}
                self.assertIn('list',opts);self.assertIn('records',opts)
                self.assertIn('all',{x['name'] for x in opts['reset']['options']})
                usercmd={x['name']:x for x in opts['user']['options']}['reset']
                self.assertIn('user',{x['name'] for x in usercmd['options']})
                self.assertIn('user',{o['name'] for o in opts['end']['options']})
                self.assertIsNotNone(bot.get_cog('Tickets'))
                self.assertIsNotNone(bot.get_cog('Giveaways'))
                old=bot.get_cog('StaffDirectory')
                await bot.reload_extension('cogs.staff_directory')
                self.assertIsNotNone(bot.get_cog('StaffDirectory'))
                self.assertIsNot(old,bot.get_cog('StaffDirectory'))
    async def test_ban_prefix_dispatches_ban_not_mute(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            bot=Bot();bot.db=Database(str(Path(tmp)/'bot.sqlite3'));bot.storage=LocalStorage(tmp)
            bot.tree.sync=AsyncMock(return_value=[]);bot.refresh_panels=AsyncMock()
            async with bot:
                await bot.setup_hook()
                old_user=bot._connection.user
                try:
                    bot._connection.user=SimpleNamespace(id=99)
                    for text in ('.ban @user reason','!ban @user reason','<@99> ban @user reason'):
                        message=SimpleNamespace(content=text,author=SimpleNamespace(id=10),_state=bot._connection)
                        ctx=await bot.get_context(message)
                        self.assertEqual(ctx.command.name,'ban');self.assertEqual(ctx.invoked_with,'ban')
                finally:bot._connection.user=old_user
    async def test_exec_restart_marker_completes_existing_audit(self):
        import os
        from unittest.mock import patch
        from cogs.operator_audit import begin
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'bot.sqlite3'));await db.init()
            audit_id=await begin(type('Stub',(),{'db':db})(),42,'restart');await db.close()
            bot=Bot();bot.db=Database(str(Path(tmp)/'bot.sqlite3'));bot.storage=LocalStorage(tmp)
            bot.tree.sync=AsyncMock(return_value=[]);bot.refresh_panels=AsyncMock()
            with patch.dict(os.environ,{'SU_PENDING_RESTART_ID':str(audit_id)}):
                async with bot:
                    await bot.setup_hook()
                    row=await bot.db.fetchone('SELECT result FROM su_audit WHERE id=?',(audit_id,))
                    self.assertEqual(row['result'],'started')
                    self.assertNotIn('SU_PENDING_RESTART_ID',os.environ)
                    from types import SimpleNamespace
                    ready=SimpleNamespace(user=SimpleNamespace(id=9),guilds=[],_synced_guild_ids=set(),_global_commands_synced=True,storage=bot.storage,db=bot.db,_restart_audit_id=bot._restart_audit_id,refresh_panels=AsyncMock())
                    await Bot.on_ready(ready)
                    row=await bot.db.fetchone('SELECT result FROM su_audit WHERE id=?',(audit_id,))
                    self.assertEqual(row['result'],'completed')
    async def test_su_slash_responses_are_ephemeral_and_do_not_dm_or_post(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            bot=Bot();bot.db=Database(str(Path(tmp)/'bot.sqlite3'));bot.storage=LocalStorage(tmp)
            bot.tree.sync=AsyncMock(return_value=[]);bot.refresh_panels=AsyncMock()
            async with bot:
                await bot.setup_hook()
                cmd=bot.tree.get_command('su')
                user=SimpleNamespace(id=42,bot=False,send=AsyncMock())
                channel=SimpleNamespace(send=AsyncMock())
                def interaction(user):
                    return SimpleNamespace(user=user,guild=SimpleNamespace(id=1),channel=channel,response=SimpleNamespace(defer=AsyncMock()),edit_original_response=AsyncMock(),original_response=AsyncMock(return_value=SimpleNamespace()),followup=SimpleNamespace(send=AsyncMock()))
                with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}):
                    i=interaction(user);await cmd.callback(i,'help')
                    i.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
                    self.assertIsNotNone(i.edit_original_response.await_args.kwargs['embed'])
                    self.assertTrue(i.edit_original_response.await_args.kwargs['view'].children)
                    user.send.assert_not_awaited();channel.send.assert_not_awaited()
                    outsider=SimpleNamespace(id=12,bot=False,send=AsyncMock())
                    i=interaction(outsider);await cmd.callback(i,'help')
                    self.assertIn('not authorised',i.edit_original_response.await_args.kwargs['embed'].description)
                    outsider.send.assert_not_awaited();channel.send.assert_not_awaited()
                    import discord
                    i=interaction(user)
                    with patch('cogs.operator_dashboard.page',AsyncMock(return_value=(discord.Embed(title='status'),0))):
                        await cmd.callback(i,'status')
                    self.assertEqual(i.edit_original_response.await_args.kwargs['embed'].title,'status')
                    user.send.assert_not_awaited();channel.send.assert_not_awaited()
    async def test_global_command_sync_failure_is_logged_and_retryable(self):
        import discord
        from types import SimpleNamespace
        from unittest.mock import patch
        bot=Bot()
        failure=discord.HTTPException(SimpleNamespace(status=503,reason='Unavailable'),'temporary API failure')
        bot.tree.sync=AsyncMock(side_effect=[failure,[]])
        with self.assertLogs('bot',level='ERROR'):
            self.assertIsNone(await bot.sync_global_commands())
        self.assertFalse(bot._global_commands_synced)
        self.assertEqual(await bot.sync_global_commands(),[])
        self.assertTrue(bot._global_commands_synced)
        self.assertEqual(bot.tree.sync.await_count,2)

    async def test_sync_removes_duplicate_server_feature_groups(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        groups={name:SimpleNamespace(name=name) for name in ('ticket','health','reactionrole')}
        tree=SimpleNamespace(clear_commands=Mock(),add_command=Mock(),get_command=lambda name:groups.get(name),sync=AsyncMock(return_value=[]))
        fake=SimpleNamespace(tree=tree,_synced_guild_ids=set());guild=SimpleNamespace(id=123,name='Test')
        self.assertTrue(await Bot.sync_guild_commands(fake,guild))
        names=[call.args[0].name for call in tree.add_command.call_args_list]
        self.assertEqual(names,['admin','stafflist','adminlog'])
        stafflist=tree.add_command.call_args_list[1].args[0]
        self.assertEqual({command.name for command in stafflist.commands},{'roles','rewards','preview','status','config'})
        for name in groups: self.assertNotIn(name,names)
        self.assertNotIn('gw',names)
        self.assertTrue(all(call.kwargs['guild'] is guild for call in tree.add_command.call_args_list))
        tree.sync.assert_awaited_once_with(guild=guild)
    async def test_global_ticket_command_payload_contains_panel_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot=Bot();bot.db=Database(str(Path(tmp)/'bot.sqlite3'));bot.storage=LocalStorage(tmp)
            bot.tree.sync=AsyncMock(return_value=[]);bot.refresh_panels=AsyncMock()
            async with bot:
                await bot.setup_hook()
                payload=bot.tree.get_command('ticket').to_dict(bot.tree)
                names={entry['name'] for entry in payload['options']}
                self.assertTrue({'question-set','question-list','question-remove'} <= names)
                for name in ('reactionrole','health'):
                    self.assertIsNotNone(bot.tree.get_command(name))
