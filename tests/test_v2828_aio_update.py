import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch

import discord
from core.database import Database
from core.config_store import load_config,save_config
import cogs.tickets  # load command annotations before patching Discord channel classes
import cogs.setup_check  # load readiness annotations before patching Discord channel classes
import cogs.staff_onboarding_commands  # load onboarding/private-strike annotations before patching Discord channel classes
from cogs.aio_update import plan,execute,open_update,resolve_intent,configure_workflow_channel

class Role:
    def __init__(self,id,position=0):self.id=id;self.position=position;self.permissions=SimpleNamespace(administrator=False)
class Category:
    def __init__(self,id,name):self.id=id;self.name=name;self.mention=f'<#{id}>'
    def permissions_for(self,obj):return SimpleNamespace(view_channel=False)
class Text(Category):pass

class AIOUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.manager=Role(10,2);self.everyone=Role(1);self.me=Role(99,9)
        self.actor=SimpleNamespace(id=100,guild_permissions=SimpleNamespace(manage_channels=True,administrator=False))
        self.channels=[];self.next_id=200
        self.guild=SimpleNamespace(id=1,owner_id=100,me=self.me,default_role=self.everyone,roles=[self.everyone,self.manager],members=[],chunked=True)
        self.guild.get_role=lambda i:next((r for r in self.guild.roles if r.id==i),None)
        self.guild.fetch_channels=AsyncMock(side_effect=lambda:list(self.channels))
        self.guild.fetch_member=AsyncMock(return_value=self.actor)
        def create(cls,name,**kw):
            self.next_id+=1;obj=cls(self.next_id,name);obj.kw=kw;self.channels.append(obj);return obj
        self.guild.create_category=AsyncMock(side_effect=lambda name,**kw:create(Category,name,**kw))
        self.guild.create_text_channel=AsyncMock(side_effect=lambda name,**kw:create(Text,name,**kw))
        self.bot=SimpleNamespace(db=self.db)
        self.i=SimpleNamespace(guild=self.guild,user=self.actor,response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        cfg=await load_config(self.db,'1');cfg['roles']['manager_role_ids']=['10'];await save_config(self.db,'1',cfg)
        self.patches=[patch('cogs.aio_update.discord.CategoryChannel',Category),patch('cogs.aio_update.discord.TextChannel',Text),patch('cogs.aio_update.can_manage_exact_config',AsyncMock(return_value=True))]
        for p in self.patches:p.start()
    async def asyncTearDown(self):
        for p in self.patches:p.stop()
        await self.db.close();self.tmp.cleanup()
    async def test_preview_is_non_mutating_and_confirmed_create_is_idempotent(self):
        await open_update(self.bot,self.i)
        self.guild.create_category.assert_not_awaited();self.guild.create_text_channel.assert_not_awaited()
        cfg,items,by_id=await plan(self.bot,self.guild)
        self.assertTrue(all(x['state']=='create' for x in items))
        await execute(self.bot,self.i,cfg,items,by_id)
        self.assertEqual((self.guild.create_category.await_count,self.guild.create_text_channel.await_count),(5,19))
        self.assertIn('Moved: none',self.i.followup.send.await_args.args[0])
        linked=await load_config(self.db,'1')
        self.assertTrue(await self.db.fetchone('SELECT channel_id FROM manager_health_channels WHERE guild_id=?',('1',)))
        onboarding=await self.db.fetchone('SELECT panel_channel_id,audit_channel_id FROM staff_onboarding_settings WHERE guild_id=?',('1',))
        self.assertEqual(onboarding['panel_channel_id'],linked['channels']['staff_onboarding_panel_channel_id'])
        self.assertEqual(onboarding['audit_channel_id'],linked['channels']['staff_onboarding_audit_channel_id'])
        app=await self.db.fetchone('SELECT panel_channel_id,review_channel_id,accepted_channel_id,denied_channel_id FROM staff_app_settings WHERE guild_id=?',('1',))
        self.assertEqual(app['review_channel_id'],linked['channels']['application_review_channel_id'])
        self.assertEqual(app['panel_channel_id'],linked['channels']['application_panel_channel_id'])
        strike=await self.db.fetchone('SELECT log_channel_id FROM strike_settings WHERE guild_id=?',('1',))
        private_review=await self.db.fetchone('SELECT channel_id FROM private_strike_settings WHERE guild_id=?',('1',))
        self.assertEqual(strike['log_channel_id'],linked['channels']['strike_log_channel_id'])
        self.assertEqual(private_review['channel_id'],linked['channels']['private_strike_review_channel_id'])
        calls=(self.guild.create_category.await_count,self.guild.create_text_channel.await_count)
        cfg,items,by_id=await plan(self.bot,self.guild);self.assertTrue(all(x['state']=='reuse' for x in items))
        await execute(self.bot,self.i,cfg,items,by_id)
        self.assertEqual((self.guild.create_category.await_count,self.guild.create_text_channel.await_count),calls)
    async def test_aio_preview_includes_partial_staff_workflow_inventory(self):
        dashboard=SimpleNamespace(db=self.db,bot=SimpleNamespace(get_cog=Mock(return_value=None)))
        from cogs.setup_check import additional_feature_inventory
        await additional_feature_inventory(dashboard,self.guild,await load_config(self.db,'1'))
        self.bot.get_cog=Mock(return_value=dashboard)
        await open_update(self.bot,self.i)
        self.assertEqual(self.i.followup.send.await_count,2)
        inventory=self.i.followup.send.await_args_list[1].args[0]
        self.assertIn('Additional staff workflow inventory (partial)',inventory)
        self.assertIn('Applications: NOT CONFIGURED',inventory)

    async def test_aio_preview_tolerates_unknown_discord_channel_types_safely(self):
        self.guild.fetch_channels = AsyncMock(side_effect=discord.InvalidData(
            'Unknown channel type 20 for channel ID 123.'))
        self.guild._state = SimpleNamespace(http=SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=[
            {'id': '123', 'type': 20, 'name': 'Support Tickets'},
        ])))

        await open_update(self.bot, self.i)

        preview = self.i.followup.send.await_args.args[0]
        self.assertIn('same-name channel exists or has an unsupported type', preview)
        self.assertIn('Support Tickets', preview)
        self.guild.create_category.assert_not_awaited()
        self.guild.create_text_channel.assert_not_awaited()
        self.guild._state.http.get_all_guild_channels.assert_awaited_once_with(self.guild.id)

    async def test_aio_reuses_channels_already_configured_by_features(self):
        channel=Text(42,'manager-health-alerts');self.channels.append(channel)
        await self.db.execute('INSERT INTO manager_health_channels(guild_id,channel_id) VALUES(?,?)',('1','42'))
        _,items,_=await plan(self.bot,self.guild)
        health=next(item for item in items if item['key']=='health_manager_channel_id')
        self.assertEqual((health['state'],health['id']),('reuse','42'))

    async def test_aio_does_not_replace_existing_feature_destination(self):
        await self.db.execute('INSERT INTO manager_health_channels(guild_id,channel_id) VALUES(?,?)',('1','42'))
        self.assertFalse(await configure_workflow_channel(self.bot,1,'health_manager_channel_id',99))
        row=await self.db.fetchone('SELECT channel_id FROM manager_health_channels WHERE guild_id=?',('1',))
        self.assertEqual(row['channel_id'],'42')

    async def test_name_collisions_and_stale_ids_are_skipped(self):
        self.channels.append(Category(7,'Support Tickets'))
        cfg=await load_config(self.db,'1');cfg['channels']['staff_report_category_id']='999';await save_config(self.db,'1',cfg)
        _,items,_=await plan(self.bot,self.guild)
        states={x['key']:x for x in items}
        self.assertEqual(states['general_ticket_category_id']['state'],'skip')
        self.assertIn('same-name',states['general_ticket_category_id']['why'])
        self.assertEqual(states['staff_report_category_id']['state'],'skip')
        self.assertIn('missing',states['staff_report_category_id']['why'])
    async def test_uncertain_create_blocks_retry_even_after_restart(self):
        cfg,items,by_id=await plan(self.bot,self.guild)
        self.guild.create_category=AsyncMock(side_effect=RuntimeError('response lost'))
        await execute(self.bot,self.i,cfg,items[:1],by_id)
        intent=await self.db.fetchone('SELECT * FROM aio_channel_intents')
        self.assertEqual(intent['state'],'uncertain')
        _,new,_=await plan(self.bot,self.guild)
        self.assertEqual(new[0]['state'],'skip')
        self.assertEqual(self.guild.create_category.await_count,1)
        self.channels.append(Category(7,'Support Tickets'))
        result=await resolve_intent(self.bot,self.i,new[0]['key'],None,True)
        self.assertIn('same-name',result)
        self.assertIsNotNone(await self.db.fetchone('SELECT * FROM aio_channel_intents'))
    async def test_only_initiator_may_confirm_and_changed_plan_refuses(self):
        await open_update(self.bot,self.i)
        view=self.i.followup.send.await_args.kwargs['view']
        other=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=101,guild_permissions=self.actor.guild_permissions),response=SimpleNamespace(send_message=AsyncMock()))
        await view.children[0].callback(other)
        self.assertIn('initiating',other.response.send_message.await_args.args[0])
        self.channels.append(Category(7,'Support Tickets'))
        await view.children[0].callback(self.i)
        self.assertIn('changed',self.i.followup.send.await_args.args[0])
        self.guild.create_category.assert_not_awaited()
