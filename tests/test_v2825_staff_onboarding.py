import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch
import aiohttp
import discord
from core.database import Database,now_epoch
from cogs.staff_onboarding import StaffOnboarding,OnboardingView


class Entity:
    def __init__(self,id,position=0,name='name'):
        self.id=id;self.position=position;self.name=name;self.roles=[];self.bot=False
        self.guild_permissions=SimpleNamespace(administrator=False)
        self.permissions=SimpleNamespace(administrator=False)

class Role(Entity):pass

class Channel:
    def __init__(self,id,guild,**kw):
        self.id=id;self.guild=guild;self.name=kw.get('name','notebook');self.topic=kw.get('topic');self.category_id=kw.get('category_id');self.overwrites=kw.get('overwrites',{})
        self.send=AsyncMock();self.edit=AsyncMock();self.fetch_message=AsyncMock()
    def permissions_for(self,obj):
        return SimpleNamespace(view_channel=True,send_messages=True,send_messages_in_threads=True,read_message_history=True,create_private_threads=True,manage_threads=obj.id in (32,99),manage_channels=True,embed_links=True)

class Category(Channel):pass

class Thread:
    def __init__(self,id,guild,parent_id,name,owner_id):
        self.id=id;self.guild=guild;self.parent_id=parent_id;self.name=name;self.owner_id=owner_id;self.invitable=False;self.archived=False
        self.ids={owner_id};self.send=AsyncMock(return_value=SimpleNamespace(id=81));self.edit=AsyncMock();self.remove_user=AsyncMock()
        self.add_user=AsyncMock(side_effect=self._add);self.fetch_members=AsyncMock(side_effect=self._members)
    def is_private(self):return True
    async def _add(self,member):self.ids.add(member.id)
    async def _members(self):return [SimpleNamespace(id=x) for x in self.ids]


class StaffOnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.staffrole=Role(30,2,'Moderator');self.seniorrole=Role(31,3,'Senior');self.manager=Role(32,5,'Manager');self.default=Role(1)
        self.botmember=Entity(99);self.user=Entity(10,name='person');self.user.roles=[self.staffrole]
        self.guild=SimpleNamespace(id=1,name='Test Server',chunked=True,owner_id=500,default_role=self.default,me=self.botmember,roles=[self.default,self.staffrole,self.seniorrole,self.manager],members=[self.user,self.botmember])
        self.category=Category(70,self.guild);self.parent=Channel(60,self.guild)
        self.channels={60:self.parent,70:self.category}
        self.guild.get_channel=lambda n:self.channels.get(n)
        self.guild.get_role=lambda n:{1:self.default,30:self.staffrole,31:self.seniorrole,32:self.manager}.get(n)
        self.guild.get_member=lambda n:next((m for m in self.guild.members if m.id==n),None)
        async def fetch_channel(n):return self.channels[n]
        self.guild.fetch_channel=AsyncMock(side_effect=fetch_channel);self.guild.fetch_member=AsyncMock(return_value=self.user)
        self.guild.create_text_channel=AsyncMock()
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99),add_view=Mock())
        self.service=StaffOnboarding(self.bot);self.bot.get_cog=lambda _:self.service
        self.patches=[patch('cogs.staff_onboarding.discord.TextChannel',Channel),patch('cogs.staff_onboarding.discord.CategoryChannel',Category),patch('cogs.staff_onboarding.discord.Thread',Thread),patch('cogs.staff_onboarding.discord.Role',Role),patch('cogs.staff_onboarding.load_config',AsyncMock(return_value={})),patch('cogs.staff_onboarding.sensitive_manager_roles',return_value=[self.manager])]
        for p in self.patches:p.start()
        await self.db.execute("INSERT INTO staff_onboarding_settings(guild_id,enabled,baseline_ready,panel_channel_id,announcement_channel_id,audit_channel_id,announcements_enabled,archive_on_remove,panel_mode) VALUES('1',1,1,'60','61','62',1,1,'private')")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,emoji,notebook_category_id,senior_role_id,welcome,guide,rules,training) VALUES('1','30','🛡️','70','31','Welcome','Guide','Rules','Training')")

    async def asyncTearDown(self):
        for p in reversed(self.patches):p.stop()
        await self.db.close();self.tmp.cleanup()

    async def record(self):return await self.db.fetchone("SELECT * FROM staff_onboarding_members WHERE guild_id='1' AND user_id='10'")
    async def pending(self):await self.service.observe(self.guild,self.user)

    async def test_default_panel_mode_is_shared_and_legacy_private_is_upgraded_once(self):
        await self.db.execute("INSERT INTO staff_onboarding_settings(guild_id,enabled,baseline_ready,panel_channel_id,audit_channel_id,panel_mode) VALUES('2',1,1,'60','62','private')")
        await self.db.execute("DELETE FROM schema_migrations WHERE name='onboarding_shared_panel_default_v1'")
        await self.db.init()
        migrated=await self.db.fetchone("SELECT panel_mode,baseline_ready FROM staff_onboarding_settings WHERE guild_id='2'")
        self.assertEqual((migrated['panel_mode'],migrated['baseline_ready']),('shared',0))
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='private' WHERE guild_id='2'")
        await self.db.init()
        self.assertEqual((await self.db.fetchone("SELECT panel_mode FROM staff_onboarding_settings WHERE guild_id='2'"))['panel_mode'],'private')
        await self.db.execute("INSERT INTO staff_onboarding_settings(guild_id,panel_channel_id,audit_channel_id) VALUES('3','60','62')")
        self.assertEqual((await self.db.fetchone("SELECT panel_mode FROM staff_onboarding_settings WHERE guild_id='3'"))['panel_mode'],'shared')

    async def test_legacy_notebook_name_and_welcome_message_are_queued_for_safe_refresh(self):
        await self.db.execute("UPDATE staff_onboarding_roles SET notebook_template='{emoji}-{username}-notebook' WHERE guild_id='1' AND role_id='30'")
        await self.db.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,notebook_id,notebook_state,resources_message_id,resources_state,updated_at) VALUES('1','10','30','completed','70','ready','91','sent',1)")
        await self.db.execute("DELETE FROM schema_migrations WHERE name='onboarding_notebook_welcome_v1'")
        await self.db.init()
        config=await self.db.fetchone("SELECT notebook_template FROM staff_onboarding_roles WHERE guild_id='1' AND role_id='30'")
        row=await self.record()
        self.assertEqual(config['notebook_template'],'【📗】{username}-notebook')
        self.assertEqual((row['notebook_state'],row['resources_state']),('dirty','dirty'))

    async def test_silent_baseline_then_new_staff_detected_once(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET baseline_ready=0")
        self.assertTrue(await self.service.baseline(self.guild))
        self.assertEqual((await self.record())['status'],'baseline')
        self.assertEqual(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='welcome'"),[])
        new=Entity(11,name='new');new.roles=[self.staffrole]
        await self.service.observe(self.guild,new);await self.service.observe(self.guild,new)
        row=await self.db.fetchone("SELECT * FROM staff_onboarding_members WHERE user_id='11'")
        self.assertEqual(row['status'],'pending')
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='welcome'")),1)

    async def test_member_fetch_connection_error_is_recorded_and_retried_later(self):
        await self.pending()
        self.guild.fetch_member.side_effect=aiohttp.ClientError('temporary connector timeout')

        async with self.service.member_lock(1,10):
            await self.service.process_member(self.guild,10)

        row=await self.record()
        self.assertEqual(row['status'],'pending')
        self.assertIn('temporary Discord connection error',row['last_error'])

    async def test_new_staff_observation_and_notice_are_atomic(self):
        await self.db.execute("CREATE TRIGGER fail_new_welcome BEFORE INSERT ON staff_onboarding_events WHEN NEW.kind='welcome' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.pending()
        self.assertIsNone(await self.record())

    async def test_private_thread_panel_and_denial_of_wrong_message(self):
        await self.pending()
        async def create_thread(**kw):
            thread=Thread(80,self.guild,60,kw['name'],99);self.channels[80]=thread;return thread
        self.parent.create_thread=AsyncMock(side_effect=create_thread)
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        row=await self.record();self.assertEqual((row['thread_state'],row['panel_state']),('ready','sent'))
        thread=self.channels[80];self.assertEqual(thread.ids,{99,10});self.assertFalse(thread.invitable)
        panel_call=thread.send.await_args.kwargs
        self.assertIsInstance(panel_call['embed'],discord.Embed)
        self.assertEqual(panel_call['embed'].title,'Welcome to the staff team')
        self.assertIsInstance(panel_call['view'],OnboardingView)
        self.assertIn('no longer active',await self.service.decide(self.guild,self.user,80,999,'yes'))
        with patch.object(self.service,'process_member',AsyncMock()):
            self.assertIn('declined',await self.service.decide(self.guild,self.user,80,81,'no'))
        self.assertEqual((await self.record())['status'],'declined')
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='declined' AND delivery='pending'")),1)
        self.assertIn('no longer active',await self.service.decide(self.guild,self.user,80,81,'yes'))

    async def test_private_panel_requires_embed_links_before_thread_creation(self):
        await self.pending()
        original=self.parent.permissions_for
        def permissions(obj):
            perms=original(obj)
            if obj.id==99:perms.embed_links=False
            return perms
        self.parent.permissions_for=permissions
        self.parent.create_thread=AsyncMock()

        async with self.service.member_lock(1,10):
            await self.service.process_member(self.guild,10)

        self.parent.create_thread.assert_not_awaited()
        self.assertIn('Embed Links',(await self.record())['last_error'])

    async def test_non_manager_manage_threads_blocks_private_panel_before_creation(self):
        await self.pending()
        original=self.parent.permissions_for
        def permissions(obj):
            perms=original(obj)
            if obj.id==self.staffrole.id:perms.manage_threads=True
            return perms
        self.parent.permissions_for=permissions
        self.parent.create_thread=AsyncMock()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.parent.create_thread.assert_not_awaited()
        self.assertIn('Manage Threads',(await self.record())['last_error'])

    async def test_unknown_thread_participant_blocks_panel(self):
        await self.pending();outsider=Entity(77);self.guild.members.append(outsider)
        async def create_thread(**kw):
            thread=Thread(80,self.guild,60,kw['name'],99);thread.ids.add(77);self.channels[80]=thread;return thread
        self.parent.create_thread=AsyncMock(side_effect=create_thread)
        with patch('cogs.staff_onboarding.sensitive_manager',return_value=False):
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.channels[80].send.assert_not_awaited()
        self.assertEqual((await self.record())['thread_state'],'uncertain')

    async def test_monitor_marks_unsafe_existing_thread_once_without_editing_it(self):
        await self.pending();thread=Thread(80,self.guild,60,'marker',99);thread.ids={99,10,77};self.channels[80]=thread
        await self.service.update(1,10,thread_id='80',thread_marker='marker',thread_state='ready',panel_state='sent',panel_message_id='81')
        with patch('cogs.staff_onboarding.sensitive_manager',return_value=False):
            await self.service.monitor_guild(self.guild);await self.service.monitor_guild(self.guild)
        row=await self.record();self.assertEqual(row['thread_state'],'uncertain')
        self.assertIn('privacy could not be verified',row['last_error'])
        events=await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='privacy_thread'")
        self.assertEqual(len(events),1);self.assertEqual((events[0]['delivery'],events[0]['destination_id']),('pending','62'))
        thread.edit.assert_not_awaited();thread.remove_user.assert_not_awaited()
        self.assertIn('no longer active',await self.service.decide(self.guild,self.user,80,81,'yes'))
        self.assertEqual((await self.record())['status'],'pending')

    async def test_thread_resolution_rechecks_parent_privacy_and_owner_membership(self):
        await self.pending();thread=Thread(80,self.guild,60,'marker',99);thread.ids={99,10};self.channels[80]=thread
        await self.service.update(1,10,thread_id='80',thread_marker='marker',thread_state='uncertain')
        original=self.parent.permissions_for
        def unsafe(obj):
            perms=original(obj)
            if obj.id==self.staffrole.id:perms.manage_threads=True
            return perms
        self.parent.permissions_for=unsafe
        result=await self.service.resolve(self.guild,self.user,'thread',object_id=80)
        self.assertIn('parent permissions',result);self.assertEqual((await self.record())['thread_state'],'uncertain')
        self.parent.permissions_for=original;thread.ids.remove(10)
        result=await self.service.resolve(self.guild,self.user,'thread',object_id=80)
        self.assertIn('not in the private thread',result);self.assertEqual((await self.record())['thread_state'],'uncertain')
        thread.ids.add(10)
        result=await self.service.resolve(self.guild,self.user,'thread',object_id=80)
        self.assertIn('verified',result);self.assertEqual((await self.record())['thread_state'],'ready')

    async def test_monitor_existing_notebook_detects_privacy_change_and_keeps_evidence(self):
        await self.pending();channel=Channel(90,self.guild,topic='notebook-marker',category_id=70);self.channels[90]=channel
        await self.service.update(1,10,status='completed',notebook_id='90',notebook_marker='notebook-marker',notebook_state='ready',resources_state='sent',resources_message_id='91')
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=False):
            await self.service.monitor_guild(self.guild);await self.service.monitor_guild(self.guild)
        row=await self.record();self.assertEqual(row['notebook_state'],'uncertain');self.assertEqual(row['resources_message_id'],'91')
        self.assertEqual(row['status'],'completed')
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='privacy_notebook'")),1)
        channel.edit.assert_not_awaited();channel.send.assert_not_awaited()

    async def test_monitor_detects_broadened_archived_notebook(self):
        await self.pending();self.user.roles=[];await self.service.observe(self.guild,self.user)
        channel=Channel(90,self.guild,name='archived-old',topic='marker',overwrites={self.default:discord.PermissionOverwrite(view_channel=True)})
        self.channels[90]=channel
        await self.service.update(1,10,notebook_id='90',notebook_marker='marker',notebook_state='archived')
        await self.service.monitor_guild(self.guild)
        self.assertEqual((await self.record())['notebook_state'],'uncertain')
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='privacy_notebook'")),1)
        channel.edit.assert_not_awaited()

    async def test_privacy_alert_and_pause_are_atomic(self):
        await self.pending();await self.service.update(1,10,notebook_id='90',notebook_state='ready')
        await self.db.execute("CREATE TRIGGER fail_privacy BEFORE INSERT ON staff_onboarding_events WHEN NEW.kind='privacy_notebook' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):await self.service.privacy_issue('1','10','notebook','90','test')
        self.assertEqual((await self.record())['notebook_state'],'ready')

    async def test_undeliverable_welcome_events_do_not_starve_private_alerts(self):
        self.channels[61]=Channel(61,self.guild);self.channels[62]=Channel(62,self.guild)
        self.channels[62].send=AsyncMock(return_value=SimpleNamespace(id=88))
        for _ in range(30):
            await self.service.event(1,'welcome',uid=777,role_id=30,delivery='pending',destination=61)
        alert=await self.service.event(1,'privacy_notebook',uid=10,delivery='pending',destination=62)
        with patch('cogs.staff_onboarding.safe_review_channel',AsyncMock(return_value=True)):
            await self.service.deliver_events(self.guild)
            self.channels[62].send.assert_not_awaited()
            await self.service.deliver_events(self.guild)
        self.channels[62].send.assert_awaited_once()
        self.assertEqual((await self.db.fetchone('SELECT delivery FROM staff_onboarding_events WHERE id=?',(alert,)))['delivery'],'sent')
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='welcome' AND delivery='pending'")),30)

    async def test_monitor_disabled_onboarding_still_checks_existing_notebook(self):
        await self.pending();channel=Channel(90,self.guild,topic='marker');self.channels[90]=channel
        await self.service.update(1,10,notebook_id='90',notebook_marker='marker',notebook_state='ready')
        await self.db.execute("UPDATE staff_onboarding_settings SET enabled=0 WHERE guild_id='1'")
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=False):await self.service.monitor_guild(self.guild)
        self.assertEqual((await self.record())['notebook_state'],'uncertain')

    async def test_notebook_and_resources_required_before_completed(self):
        await self.pending();await self.service.update(1,10,status='accepted')
        async def create(name,**kw):
            channel=Channel(90,self.guild,name=name,topic=kw['topic'],category_id=kw['category'].id,overwrites=kw['overwrites'])
            channel.send=AsyncMock(return_value=SimpleNamespace(id=91));self.channels[90]=channel;return channel
        self.guild.create_text_channel.side_effect=create
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=True):
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            row=await self.record();self.assertEqual((row['status'],row['notebook_state'],row['resources_state']),('completed','ready','sent'))
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.guild.create_text_channel.assert_awaited_once();self.channels[90].send.assert_awaited_once()
        ow=self.guild.create_text_channel.await_args.kwargs['overwrites']
        self.assertFalse(ow[self.default].view_channel);self.assertTrue(ow[self.user].view_channel);self.assertTrue(ow[self.manager].view_channel)

    async def test_unsafe_notebook_never_receives_resources(self):
        await self.pending();await self.service.update(1,10,status='accepted')
        async def create(name,**kw):
            channel=Channel(90,self.guild,name=name,topic=kw['topic'],category_id=70,overwrites=kw['overwrites']);self.channels[90]=channel;return channel
        self.guild.create_text_channel.side_effect=create
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=False):
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.channels[90].send.assert_not_awaited()
        row=await self.record();self.assertEqual((row['status'],row['notebook_state']),('accepted','uncertain'))

    async def test_role_promotion_reuses_private_notebook_and_edits_resources(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET guide_channel_id='61'")
        await self.pending();await self.service.update(1,10,status='accepted')
        async def create(name,**kw):
            channel=Channel(90,self.guild,name=name,topic=kw['topic'],category_id=70,overwrites=kw['overwrites'])
            channel.send=AsyncMock(return_value=SimpleNamespace(id=91));self.channels[90]=channel;return channel
        self.guild.create_text_channel.side_effect=create
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=True):
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            channel=self.channels[90]
            async def edit(**kw):channel.name=kw['name'];channel.category_id=kw['category'].id;channel.overwrites=kw['overwrites']
            channel.edit.side_effect=edit
            message=SimpleNamespace(id=91,author=SimpleNamespace(id=99),edit=AsyncMock());channel.fetch_message.return_value=message
            await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id,welcome,guide,rules,training) VALUES('1','31','70','New welcome','New guide','New rules','New training')")
            self.user.roles=[self.staffrole,self.seniorrole];await self.service.observe(self.guild,self.user)
            self.assertEqual((await self.record())['status'],'accepted')
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.guild.create_text_channel.assert_awaited_once();channel.send.assert_awaited_once();message.edit.assert_awaited_once()
        self.assertEqual(self.guild.create_text_channel.await_args.kwargs['name'],'【📗】person-notebook')
        row=await self.record();self.assertEqual((row['status'],row['role_id'],row['resources_message_id']),('completed','31','91'))
        welcome=message.edit.await_args.kwargs['embed']
        self.assertEqual(welcome.title,'👋 Welcome to Test Server!')
        self.assertIn('<#61>',welcome.description)

    async def test_uncertain_create_does_not_duplicate(self):
        await self.pending();await self.service.update(1,10,status='accepted')
        self.guild.create_text_channel.side_effect=RuntimeError('response lost')
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.guild.create_text_channel.assert_awaited_once()
        self.assertEqual((await self.record())['notebook_state'],'uncertain')

    async def test_removal_archives_and_denies_owner(self):
        await self.pending();marker='staff-notebook:1:10:marker'
        channel=Channel(90,self.guild,name='staff',topic=marker,category_id=70,overwrites={self.default:discord.PermissionOverwrite(view_channel=False),self.user:discord.PermissionOverwrite(view_channel=True),self.manager:discord.PermissionOverwrite(view_channel=True),self.botmember:discord.PermissionOverwrite(view_channel=True)})
        self.channels[90]=channel
        async def edit(**kwargs):channel.overwrites=kwargs['overwrites'];channel.name=kwargs['name']
        channel.edit.side_effect=edit
        await self.service.update(1,10,notebook_id='90',notebook_marker=marker,notebook_state='ready',status='completed')
        self.user.roles=[];await self.service.observe(self.guild,self.user)
        row=await self.record();self.assertEqual(row['status'],'removed')
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.assertEqual((await self.record())['notebook_state'],'archived')
        ow=channel.edit.await_args.kwargs['overwrites']
        self.assertFalse(next(v.view_channel for k,v in ow.items() if k.id==10))
        self.assertEqual(len(await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE kind='staff_removed' AND delivery='pending'")),1)

    async def test_promotion_marks_existing_notebook_and_resources_dirty(self):
        await self.pending();await self.service.update(1,10,status='completed',notebook_id='90',notebook_state='ready',resources_state='sent')
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','31','70')")
        self.user.roles=[self.staffrole,self.seniorrole];await self.service.observe(self.guild,self.user)
        row=await self.record();self.assertEqual((row['role_id'],row['notebook_state'],row['resources_state'],row['status']),('31','dirty','dirty','accepted'))

    async def test_shared_panel_is_personal_and_decision_uses_stored_channel(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared',panel_title='Welcome 🐝',panel_description='Line 1\nLine 2'")
        self.parent.send=AsyncMock(return_value=SimpleNamespace(id=81));await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        row=await self.record()
        self.assertEqual((row['panel_state'],row['panel_channel_id'],row['thread_id']),('sent','60',None))
        call=self.parent.send.await_args.kwargs
        self.assertEqual(call['embed'].description,'Line 1\nLine 2')
        self.assertFalse(call['allowed_mentions'].users)
        outsider=SimpleNamespace(guild=self.guild,user=Entity(11),response=SimpleNamespace(send_message=AsyncMock()))
        await OnboardingView(self.bot,1,10).decide(outsider,'yes')
        self.assertIn('Only the staff member',outsider.response.send_message.await_args.args[0])
        self.assertIn('no longer active',await self.service.decide(self.guild,self.user,60,999,'no'))
        self.assertIn('declined',await self.service.decide(self.guild,self.user,60,81,'no'))
        self.assertEqual((await self.record())['status'],'declined')

    async def test_manager_can_use_member_panel_and_action_is_audited(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        self.parent.send=AsyncMock(return_value=SimpleNamespace(id=81))
        await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)

        manager=Entity(40,name='manager')
        manager.guild=self.guild
        interaction=SimpleNamespace(
            guild=self.guild,user=manager,channel_id=60,message=SimpleNamespace(id=81),
            response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.staff_onboarding.is_manager',AsyncMock(return_value=True)), patch.object(self.service,'process_member',AsyncMock()):
            await OnboardingView(self.bot,1,10).decide(interaction,'yes')

        row=await self.record()
        event=await self.db.fetchone("SELECT actor_id FROM staff_onboarding_events WHERE kind='accepted' ORDER BY id DESC LIMIT 1")
        self.assertEqual(row['status'],'accepted')
        self.assertEqual(event['actor_id'],'40')
        interaction.response.defer.assert_awaited_once()
        interaction.followup.send.assert_awaited_once()

    async def test_manager_can_decline_onboarding_panel(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        self.parent.send=AsyncMock(return_value=SimpleNamespace(id=81))
        await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        manager=Entity(40,name='manager');manager.guild=self.guild
        interaction=SimpleNamespace(
            guild=self.guild,user=manager,channel_id=60,message=SimpleNamespace(id=81),
            response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.staff_onboarding.is_manager',AsyncMock(return_value=True)):
            await OnboardingView(self.bot,1,10).decide(interaction,'no')
        self.assertEqual((await self.record())['status'],'declined')
        event=await self.db.fetchone("SELECT actor_id FROM staff_onboarding_events WHERE kind='declined' ORDER BY id DESC LIMIT 1")
        self.assertEqual(event['actor_id'],'40')
        interaction.followup.send.assert_awaited_once()

    async def test_shared_panel_uncertain_send_does_not_duplicate(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        self.parent.send=AsyncMock(side_effect=RuntimeError('response lost'));await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.parent.send.assert_awaited_once()
        self.assertEqual((await self.record())['panel_state'],'uncertain')
        self.assertEqual((await self.record())['panel_channel_id'],'60')

    async def test_shared_panel_missing_permission_reports_error_without_sending(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        self.parent.send=AsyncMock();original=self.parent.permissions_for
        def permissions(obj):
            p=original(obj)
            if obj.id==99:p.embed_links=False
            return p
        self.parent.permissions_for=permissions
        await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.parent.send.assert_not_awaited();self.assertIn('Embed Links',(await self.record())['last_error'])

    async def test_shared_role_triggers_queue_separately_and_do_not_repeat(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id,welcome,guide,rules,training) VALUES('1','31','70','W','G','R','T')")
        self.user.roles=[self.staffrole,self.seniorrole]
        self.parent.send=AsyncMock(side_effect=[SimpleNamespace(id=81),SimpleNamespace(id=82)])
        await self.pending();await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.assertEqual((await self.record())['trigger_role_id'],'30')
        self.assertIn('declined',await self.service.decide(self.guild,self.user,60,81,'no'))
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.assertEqual((await self.record())['trigger_role_id'],'31')
        self.assertIn('no longer active',await self.service.decide(self.guild,self.user,60,81,'no'))
        self.assertIn('declined',await self.service.decide(self.guild,self.user,60,82,'no'))
        await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.assertEqual(self.parent.send.await_count,2)
        triggers=await self.db.fetchall('SELECT role_id,state FROM staff_onboarding_role_triggers ORDER BY role_id')
        self.assertEqual([(r['role_id'],r['state']) for r in triggers],[('30','declined'),('31','declined')])

    async def test_shared_lower_role_grant_triggers_even_when_highest_unchanged(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared',baseline_ready=0")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id,welcome,guide,rules,training) VALUES('1','31','70','W','G','R','T')")
        self.user.roles=[self.seniorrole]
        await self.service.baseline(self.guild)
        self.user.roles=[self.staffrole,self.seniorrole]
        await self.service.observe(self.guild,self.user)
        rows=await self.db.fetchall('SELECT role_id,state FROM staff_onboarding_role_triggers WHERE user_id=\'10\' ORDER BY role_id')
        self.assertEqual([(r['role_id'],r['state']) for r in rows],[('30','queued'),('31','baseline')])
        self.parent.send=AsyncMock(return_value=SimpleNamespace(id=81))
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.assertEqual((await self.record())['trigger_role_id'],'30')
        self.assertEqual((await self.record())['role_id'],'31')

    async def test_shared_role_lost_during_panel_invalidates_it_without_deleting(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id,welcome,guide,rules,training) VALUES('1','31','70','W','G','R','T')")
        self.user.roles=[self.staffrole,self.seniorrole]
        self.parent.send=AsyncMock(side_effect=[SimpleNamespace(id=81),SimpleNamespace(id=82)])
        await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.user.roles=[self.seniorrole];await self.service.observe(self.guild,self.user)
        self.assertIn('no longer active',await self.service.decide(self.guild,self.user,60,81,'no'))
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.assertEqual((await self.record())['trigger_role_id'],'31')
        self.assertEqual(self.parent.send.await_count,2)

    async def test_long_resources_deliver_full_numbered_parts_and_do_not_duplicate(self):
        from core.onboarding_resources import parts_for
        await self.pending();await self.service.update(1,10,status='accepted')
        long='🌍 Welcome!\n' * 500
        await self.db.execute("UPDATE staff_onboarding_roles SET rules=? WHERE guild_id='1' AND role_id='30'",(long,))
        async def create(name,**kw):
            channel=Channel(90,self.guild,name=name,topic=kw['topic'],category_id=70,overwrites=kw['overwrites'])
            ids=iter(range(91,120));channel.send=AsyncMock(side_effect=lambda **kwargs:SimpleNamespace(id=next(ids)))
            self.channels[90]=channel;return channel
        self.guild.create_text_channel.side_effect=create
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=True):
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            row=await self.record();self.assertEqual((row['status'],row['resources_state']),('completed','sent'))
            cfg=await self.db.fetchone("SELECT * FROM staff_onboarding_roles WHERE guild_id='1' AND role_id='30'")
            desired=parts_for(cfg,1,10)
            calls=self.channels[90].send.await_args_list
            self.assertEqual(len(calls),1+len(desired))
            self.assertEqual([c.kwargs['content'] for c in calls[1:]],[desired[k] for k in sorted(desired)])
            self.assertEqual(calls[0].kwargs['embed'].title,'👋 Welcome to Test Server!')
            self.assertIn('Hey! Welcome aboard!',calls[0].kwargs['embed'].description)
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            self.assertEqual(self.channels[90].send.await_count,len(calls))
        ledger=await self.db.fetchall('SELECT * FROM staff_onboarding_resource_parts ORDER BY part')
        self.assertEqual(len(ledger),len(desired));self.assertTrue(all(r['state']=='sent' for r in ledger))

    async def test_unconfirmed_long_part_requires_review_and_never_blindly_resends(self):
        from core.onboarding_resources import parts_for
        await self.pending();await self.service.update(1,10,status='accepted')
        await self.db.execute("UPDATE staff_onboarding_roles SET rules=? WHERE guild_id='1' AND role_id='30'",('x'*2300,))
        async def create(name,**kw):
            channel=Channel(90,self.guild,name=name,topic=kw['topic'],category_id=70,overwrites=kw['overwrites'])
            channel.send=AsyncMock(side_effect=[SimpleNamespace(id=91),RuntimeError('reply lost'),SimpleNamespace(id=93)])
            self.channels[90]=channel;return channel
        self.guild.create_text_channel.side_effect=create
        with patch('cogs.staff_onboarding.notebook_is_private',return_value=True):
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            self.assertEqual((await self.record())['resources_state'],'uncertain')
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            self.assertEqual(self.channels[90].send.await_count,2)
            cfg=await self.db.fetchone("SELECT * FROM staff_onboarding_roles WHERE guild_id='1' AND role_id='30'")
            content=parts_for(cfg,1,10)[('rules',0)]
            self.channels[90].fetch_message=AsyncMock(return_value=SimpleNamespace(id=92,author=SimpleNamespace(id=99),content=content))
            result=await self.service.resolve_resource_part(self.guild,self.user,'rules',1,92)
            self.assertIn('verified',result)
            async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
            self.assertEqual(self.channels[90].send.await_count,3)
            self.assertEqual((await self.record())['resources_state'],'sent')

    async def test_shared_panel_uncertainty_can_recover_only_matching_role_marker(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared'")
        self.parent.send=AsyncMock(side_effect=RuntimeError('reply lost'));await self.pending()
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        bad=discord.Embed();bad.set_footer(text='Staff onboarding panel 1:100:30')
        self.parent.fetch_message=AsyncMock(return_value=SimpleNamespace(id=81,author=SimpleNamespace(id=99),embeds=[bad]))
        result=await self.service.resolve(self.guild,self.user,'panel',object_id=81)
        self.assertIn('not the expected',result);self.assertEqual((await self.record())['panel_state'],'uncertain')
        good=discord.Embed();good.set_footer(text='Staff onboarding panel 1:10:30')
        self.parent.fetch_message.return_value=SimpleNamespace(id=81,author=SimpleNamespace(id=99),embeds=[good])
        result=await self.service.resolve(self.guild,self.user,'panel',object_id=81)
        self.assertIn('verified',result);self.assertEqual((await self.record())['panel_state'],'sent')
        self.assertIn('declined',await self.service.decide(self.guild,self.user,60,81,'no'))

    async def test_regranting_baselined_staff_role_sends_a_fresh_shared_panel(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET panel_mode='shared',baseline_ready=0")
        await self.service.baseline(self.guild)
        self.user.roles=[];await self.service.observe(self.guild,self.user)
        self.user.roles=[self.staffrole];await self.service.observe(self.guild,self.user)
        self.parent.send=AsyncMock(return_value=SimpleNamespace(id=82))
        async with self.service.member_lock(1,10):await self.service.process_member(self.guild,10)
        self.parent.send.assert_awaited_once()
        row=await self.record()
        self.assertEqual((row['status'],row['panel_state'],row['panel_message_id']),('pending','sent','82'))
        self.assertEqual((await self.db.fetchone("SELECT state FROM staff_onboarding_role_triggers WHERE user_id='10' AND role_id='30'"))['state'],'active')

    async def test_interrupted_resource_parts_fail_closed_on_restart(self):
        await self.pending();await self.service.update(1,10,status='accepted',resources_state='parts',resources_message_id='91')
        await self.db.execute("INSERT INTO staff_onboarding_resource_parts(guild_id,user_id,section,part,channel_id,state) VALUES('1','10','rules',0,'90','sending')")
        with patch.object(self.service,'worker',AsyncMock()):
            await self.service.cog_load();await self.service.cog_unload()
        self.assertEqual((await self.record())['resources_state'],'uncertain')
        self.assertEqual((await self.db.fetchone('SELECT state FROM staff_onboarding_resource_parts'))['state'],'uncertain')

    async def test_role_update_immediately_processes_and_delivers_panel(self):
        before=SimpleNamespace(id=10,roles=[],guild=self.guild)
        after=SimpleNamespace(id=10,roles=[self.staffrole],guild=self.guild)
        self.service.observe=AsyncMock()
        self.service.process_member=AsyncMock()
        self.service.deliver_events=AsyncMock()

        await self.service.on_member_update(before,after)

        self.service.observe.assert_awaited_once_with(self.guild,after)
        self.service.process_member.assert_awaited_once_with(self.guild,'10')
        self.service.deliver_events.assert_awaited_once_with(self.guild)

    async def test_configured_role_assignment_sends_onboarding_panel(self):
        before=SimpleNamespace(id=10,roles=[],guild=self.guild)
        self.user.guild=self.guild
        async def create_thread(**kw):
            thread=Thread(80,self.guild,60,kw['name'],99)
            self.channels[80]=thread
            return thread
        self.parent.create_thread=AsyncMock(side_effect=create_thread)

        await self.service.on_member_update(before,self.user)

        row=await self.record()
        self.assertEqual(row['status'],'pending')
        self.assertEqual((row['panel_state'],row['thread_state']),('sent','ready'))
        self.assertEqual(self.channels[80].send.await_count,1)

    async def test_regranting_removed_staff_role_sends_a_fresh_private_panel(self):
        before=SimpleNamespace(id=10,roles=[],guild=self.guild)
        self.user.guild=self.guild
        async def create_thread(**kw):
            thread=Thread(80,self.guild,60,kw['name'],99)
            self.channels[80]=thread
            return thread
        self.parent.create_thread=AsyncMock(side_effect=create_thread)

        await self.service.on_member_update(before,self.user)
        first=await self.record()
        self.assertEqual((first['status'],first['panel_state']),('pending','sent'))
        thread=self.channels[80]
        thread.send=AsyncMock(return_value=SimpleNamespace(id=82))

        removed_before=SimpleNamespace(id=10,roles=[self.staffrole],guild=self.guild)
        self.user.roles=[]
        await self.service.on_member_update(removed_before,self.user)
        self.assertEqual((await self.record())['status'],'removed')

        added_before=SimpleNamespace(id=10,roles=[],guild=self.guild)
        self.user.roles=[self.staffrole]
        await self.service.on_member_update(added_before,self.user)

        row=await self.record()
        self.assertEqual((row['status'],row['panel_state'],row['panel_message_id']),('pending','sent','82'))
        thread.send.assert_awaited_once()
        self.parent.create_thread.assert_awaited_once()

    async def test_first_staff_role_grant_during_baseline_is_not_silently_absorbed(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET baseline_ready=0")
        before=SimpleNamespace(id=10,roles=[],guild=self.guild)
        after=SimpleNamespace(id=10,roles=[self.staffrole],guild=self.guild,bot=False)
        self.service.process_member=AsyncMock()
        self.service.deliver_events=AsyncMock()

        await self.service.on_member_update(before,after)

        settings=await self.db.fetchone("SELECT baseline_ready FROM staff_onboarding_settings WHERE guild_id='1'")
        row=await self.record()
        self.assertEqual(settings['baseline_ready'],1)
        self.assertEqual((row['role_id'],row['status']),('30','pending'))
        self.service.process_member.assert_awaited_once_with(self.guild,'10')
        self.service.deliver_events.assert_awaited_once_with(self.guild)

    async def test_role_grant_is_queued_if_initial_baseline_cannot_chunk(self):
        await self.db.execute("UPDATE staff_onboarding_settings SET baseline_ready=0")
        self.guild.chunked=False
        self.guild.chunk=AsyncMock(side_effect=TimeoutError)
        before=SimpleNamespace(id=10,roles=[],guild=self.guild)
        after=SimpleNamespace(id=10,roles=[self.staffrole],guild=self.guild,bot=False)

        await self.service.on_member_update(before,after)

        self.assertIsNone(await self.record())
        queued=await self.db.fetchone("SELECT state FROM staff_onboarding_role_grants WHERE guild_id='1' AND user_id='10' AND role_id='30'")
        self.assertEqual(queued['state'],'queued')
        self.guild.chunked=True
        self.assertTrue(await self.service.baseline(self.guild))
        self.assertEqual((await self.record())['status'],'pending')
        queued=await self.db.fetchone("SELECT state FROM staff_onboarding_role_grants WHERE guild_id='1' AND user_id='10' AND role_id='30'")
        self.assertEqual(queued['state'],'processed')
