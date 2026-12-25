import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database
from cogs.tickets import Tickets,TicketModal
from cogs.staff_onboarding_commands import ResourceEditModal,OptionalResourcesModal,StaffOnboardingGroup

class Member:
    def __init__(self,id,roles):self.id=id;self.roles=[SimpleNamespace(id=x) for x in roles]

class Changes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_stats_self_only_and_nonstaff_denied(self):
        from core.config_store import load_config,save_config
        cfg=await load_config(self.db,'1');cfg['roles']['staff_team_role_ids']=['10'];await save_config(self.db,'1',cfg)
        self.db.staff_activity=AsyncMock(return_value=[{'user_id':'7','total_tickets':3,'total_giveaways':2},{'user_id':'8','total_tickets':999,'total_giveaways':999}])
        guild=SimpleNamespace(id=1,owner_id=99,get_member=lambda _:None)
        bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=50));cog=Tickets(bot)
        user=Member(7,[10]);interaction=SimpleNamespace(guild=guild,user=user,response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.tickets.discord.Member',Member):
            await cog.staffstatsme.callback(cog,interaction)
            embed=interaction.response.send_message.await_args.kwargs['embed']
            self.assertEqual([f.value for f in embed.fields],['3','2','5'])
            self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])
            outsider=SimpleNamespace(guild=guild,user=Member(8,[]),response=SimpleNamespace(send_message=AsyncMock()))
            await cog.staffstatsme.callback(cog,outsider)
            self.assertIn('Only configured staff',outsider.response.send_message.await_args.args[0])
        self.assertEqual(self.db.staff_activity.await_count,1)
    async def test_transcript_silent_only_mentions_closer(self):
        from core.config_store import load_config,save_config
        cfg=await load_config(self.db,'1');cfg['channels']['transcript_channel_id']='55';await save_config(self.db,'1',cfg)
        dest=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=123)))
        guild=SimpleNamespace(id=1,get_channel=lambda id:dest)
        cog=Tickets(SimpleNamespace(db=self.db))
        ticket={'id':1,'ticket_type':'general','is_test':0,'reopened_manager_only':0}
        self.assertEqual(await cog._upload_transcript_to_channel(guild,ticket,'hello',closer_id=7),'123')
        args=dest.send.await_args.kwargs
        self.assertTrue(args['silent']);self.assertIn('<@7>',args['content'])
        self.assertFalse(args['allowed_mentions'].users);self.assertFalse(args['allowed_mentions'].roles);self.assertFalse(args['allowed_mentions'].everyone)
        ticket['ticket_type']='staff_report';dest.send.reset_mock()
        self.assertIsNone(await cog._upload_transcript_to_channel(guild,ticket,'secret',closer_id=7));dest.send.assert_not_awaited()
    async def test_named_rules_guide_inputs_render_as_paragraphs(self):
        qs=[{'label':'Staff Guide','style':'short','required':1,'max_length':100}, {'label':'Rules acknowledgement','style':'short','required':1,'max_length':100}, {'label':'Name','style':'short','required':1,'max_length':100}]
        modal=TicketModal('general',SimpleNamespace(),qs)
        self.assertEqual([x.style for x in modal.children],[discord.TextStyle.paragraph,discord.TextStyle.paragraph,discord.TextStyle.short])
    async def test_edit_all_resources_are_optional_and_saved_atomically(self):
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','10','50')")
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_roles')
        service=SimpleNamespace(guild_locks={});bot=SimpleNamespace(db=self.db,get_cog=lambda _:service)
        interaction=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock()))
        modal=OptionalResourcesModal(bot,1,10,row)
        self.assertTrue(all(x.style==discord.TextStyle.paragraph and not x.required for x in modal.children))
        modal.inputs['welcome']._value='Optional welcome'
        with patch('cogs.staff_onboarding_commands.is_manager',AsyncMock(return_value=True)):
            await modal.on_submit(interaction)
        fresh=await self.db.fetchone('SELECT * FROM staff_onboarding_roles')
        self.assertEqual([fresh[k] for k in modal.keys],['Optional welcome','','',''])
        self.assertEqual((await self.db.fetchone('SELECT kind FROM staff_onboarding_events'))['kind'],'resources_configured')

    async def test_onboarding_readiness_accepts_empty_optional_resources(self):
        from cogs.staff_onboarding_commands import onboarding_readiness_report
        await self.db.execute("INSERT INTO staff_onboarding_settings(guild_id,enabled,baseline_ready,panel_channel_id,audit_channel_id) VALUES('1',1,1,'20','21')")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','10','50')")
        class FakeText:
            def __init__(self,channel_id,guild):self.id,self.guild,self.name=channel_id,guild,f'channel-{channel_id}'
            def permissions_for(self,_):return SimpleNamespace(view_channel=True,send_messages=True,send_messages_in_threads=True,create_private_threads=True,manage_threads=True,embed_links=True,read_message_history=True)
        class FakeCategory:
            def __init__(self,channel_id,guild):self.id,self.guild=channel_id,guild
            def permissions_for(self,_):return SimpleNamespace(view_channel=True,manage_channels=True)
        class Guild:
            id=1
            me=object()
            def __init__(self):
                self.channels={20:FakeText(20,self),21:FakeText(21,self),50:FakeCategory(50,self)}
            def get_channel(self,cid):return self.channels.get(cid)
            def get_role(self,rid):return SimpleNamespace(id=rid,name='Staff')
        guild=Guild()
        bot=SimpleNamespace(intents=SimpleNamespace(members=True))
        with (
            patch('cogs.staff_onboarding_commands.discord.TextChannel',FakeText),
            patch('cogs.staff_onboarding_commands.discord.CategoryChannel',FakeCategory),
            patch('cogs.staff_onboarding_commands.safe_review_channel',AsyncMock(return_value=True)),
            patch('cogs.staff_onboarding_commands.load_config',AsyncMock(return_value={})),
            patch('cogs.staff_onboarding_commands.sensitive_manager_roles',return_value=[SimpleNamespace(id=32,name='Manager')]),
            patch('cogs.staff_onboarding_commands.private_thread_parent_safe',return_value=True),
        ):
            label,checks,blockers=await onboarding_readiness_report(bot,self.db,guild)
        self.assertEqual(label,'READY')
        self.assertEqual(blockers,[])
        self.assertTrue(any('resource content is optional' in item for item in checks))

    async def test_onboarding_enable_needs_role_and_category_not_resource_text(self):
        await self.db.execute("INSERT INTO staff_onboarding_settings(guild_id) VALUES('1')")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','10','50')")
        role=SimpleNamespace(id=10)
        category=SimpleNamespace(id=50,guild=SimpleNamespace(id=1))
        guild=SimpleNamespace(id=1,get_role=lambda rid:role if rid==10 else None,
                              get_channel=lambda cid:category if cid==50 else None)
        service=SimpleNamespace(guild_locks={},event=AsyncMock())
        bot=SimpleNamespace(db=self.db,get_cog=lambda _:service)
        group=StaffOnboardingGroup(bot)
        interaction=SimpleNamespace(guild=guild,user=SimpleNamespace(id=20),
                                    response=SimpleNamespace(send_message=AsyncMock()))
        with (
            patch('cogs.staff_onboarding_commands.is_manager',AsyncMock(return_value=True)),
            patch('cogs.staff_onboarding_commands.discord.CategoryChannel',type(category)),
        ):
            await group.get_command('enable').callback(group,interaction,True)
        settings=await self.db.fetchone('SELECT enabled FROM staff_onboarding_settings WHERE guild_id=?',('1',))
        self.assertEqual(settings['enabled'],1)
        self.assertIn('enabled',interaction.response.send_message.await_args.args[0].lower())

    async def test_resource_editor_saves_one_section_and_guards_stale_values(self):
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id,guide) VALUES('1','10','50','old')")
        service=SimpleNamespace(guild_locks={});bot=SimpleNamespace(db=self.db,get_cog=lambda _:service)
        interaction=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock()))
        modal=ResourceEditModal(bot,1,10,'guide','old');self.assertEqual(modal.content.style,discord.TextStyle.paragraph)
        modal.content._value='new'
        with patch('cogs.staff_onboarding_commands.is_manager',AsyncMock(return_value=True)):
            await modal.on_submit(interaction)
            self.assertEqual((await self.db.fetchone('SELECT guide FROM staff_onboarding_roles'))['guide'],'new')
            stale=ResourceEditModal(bot,1,10,'guide','old');stale.content._value='other'
            await stale.on_submit(interaction)
        self.assertEqual((await self.db.fetchone('SELECT guide FROM staff_onboarding_roles'))['guide'],'new')
        self.assertIn('changed',interaction.response.send_message.await_args.args[0])

    async def test_long_resource_editor_preserves_unicode_newlines_and_independent_sections(self):
        text='\n🐝 Staff rules: be kind.  \n'*400
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id,guide,rules) VALUES('1','10','50','unchanged','old')")
        service=SimpleNamespace(guild_locks={});bot=SimpleNamespace(db=self.db,get_cog=lambda _:service)
        interaction=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock()))
        modal=ResourceEditModal(bot,1,10,'rules','old')
        from core.onboarding_resources import chunks_by_units
        chunks=chunks_by_units(text,4000)
        for field,value in zip(modal.parts,chunks+['']*(5-len(chunks))):field._value=value
        with patch('cogs.staff_onboarding_commands.is_manager',AsyncMock(return_value=True)):await modal.on_submit(interaction)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_roles')
        self.assertEqual(row['rules'],text);self.assertEqual(row['guide'],'unchanged')
        reopened=ResourceEditModal(bot,1,10,'rules',text)
        self.assertEqual(''.join(field.value for field in reopened.parts),text)
