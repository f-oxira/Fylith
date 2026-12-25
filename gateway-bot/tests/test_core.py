import discord
import asyncio
import tempfile
import unittest
import os
from pathlib import Path
from types import SimpleNamespace
from core.database import Database
from core.storage import LocalStorage
from core.config_store import load_config, save_config, DEFAULT_CONFIG
from core.checks import is_owner_or_admin
from cogs.configuration import ConfigPageView, PAGES
from cogs.tickets import TicketGroup
from cogs.giveaways import GiveawayGroup

class CoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_database_guild_isolation_and_restart(self):
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            config=await load_config(db,'1'); config['tickets']['max_tickets_per_user']=5
            await save_config(db,'1',config)
            self.assertEqual((await load_config(db,'2'))['tickets']['max_tickets_per_user'],1)
            await db.close(); await db.init()
            self.assertEqual((await load_config(db,'1'))['tickets']['max_tickets_per_user'],5)
            await db.close()
    async def test_transcript_is_local_and_storage_permissions_are_private(self):
        with tempfile.TemporaryDirectory() as d:
            transcripts=Path(d)/'transcripts';transcripts.mkdir(mode=0o700)
            if os.name=='posix':os.chmod(transcripts,0o755)
            storage=LocalStorage(d); await storage.init()
            path=await storage.store_transcript(12,'hello')
            self.assertEqual(Path(path).read_text(), 'hello')
            self.assertEqual(Path(path).stat().st_mode & 0o077, 0)
            if os.name=='posix':self.assertEqual(transcripts.stat().st_mode & 0o777,0o700)

    async def test_runtime_data_directory_is_created_private(self):
        if os.name!='posix':self.skipTest('POSIX permissions are unavailable')
        with tempfile.TemporaryDirectory() as d:
            data=Path(d)/'runtime';await LocalStorage(data).init()
            self.assertEqual(data.stat().st_mode & 0o777,0o700)
            self.assertEqual((data/'transcripts').stat().st_mode & 0o777,0o700)

    async def test_runtime_data_directory_must_be_private(self):
        if os.name!='posix':self.skipTest('POSIX permissions are unavailable')
        with tempfile.TemporaryDirectory() as d:
            data=Path(d)/'runtime';data.mkdir(mode=0o700);os.chmod(data,0o755)
            with self.assertRaisesRegex(PermissionError,'Runtime data directory'):
                await LocalStorage(data).init()

    async def test_transcript_storage_accepts_private_external_volume(self):
        if not hasattr(os,'symlink'):self.skipTest('Symbolic links unavailable')
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as elsewhere:
            transcripts=Path(d)/'transcripts';transcripts.symlink_to(elsewhere,target_is_directory=True)
            await LocalStorage(d).init()
            self.assertTrue(transcripts.is_symlink())
            self.assertEqual((transcripts.stat().st_mode & 0o077),0)

    async def test_transcript_storage_rejects_broad_symlink_target_without_chmod(self):
        if not hasattr(os,'symlink') or os.name!='posix':self.skipTest('POSIX symbolic links unavailable')
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as elsewhere:
            os.chmod(elsewhere,0o755)
            transcripts=Path(d)/'transcripts';transcripts.symlink_to(elsewhere,target_is_directory=True)
            with self.assertRaisesRegex(PermissionError,'already be private'):
                await LocalStorage(d).init()
            self.assertEqual(Path(elsewhere).stat().st_mode & 0o777,0o755)

    async def test_transcript_write_refuses_directory_if_its_permissions_widen(self):
        if os.name!='posix':self.skipTest('POSIX permissions are unavailable')
        with tempfile.TemporaryDirectory() as d:
            storage=LocalStorage(d);await storage.init()
            transcripts=Path(d)/'transcripts';os.chmod(transcripts,0o755)
            with self.assertRaisesRegex(PermissionError,'Transcript directory'):
                await storage.store_transcript(12,'private content')
            self.assertFalse((transcripts/'ticket-12.txt').exists())
    async def test_dashboard_page_components_fit(self):
        guild=SimpleNamespace(id=1, roles=[], channels=[])
        for page,specs in PAGES.items():
            for n in range(len(specs)):
                view=ConfigPageView(page,None,DEFAULT_CONFIG,guild,n)
                self.assertLessEqual(len(view.children),25)
                for child in view.children: child.to_component_dict()
    async def test_command_groups_registered(self):
        for group in (TicketGroup(name='ticket',description='Tickets'), GiveawayGroup(name='gw',description='Giveaways')):
            self.assertIn('blacklist', [c.name for c in group.commands])
    async def test_admin_permission_requires_real_bit_or_owner(self):
        guild=SimpleNamespace(owner_id=1,get_member=lambda x: SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        self.assertTrue(is_owner_or_admin(guild, SimpleNamespace(id=1)))
        self.assertFalse(is_owner_or_admin(guild, SimpleNamespace(id=2)))

class GiveawaySafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Database(str(Path(self.tmp.name)/'bot.sqlite3')); await self.db.init()
        self.gw_id=await self.db.execute("INSERT INTO giveaways (guild_id,prize,host_id,duration,winner_count,status,ends_at_epoch,created_at) VALUES (?,?,?,?,?,'active',?,?)", ('1','Prize','9',60,1,9999999999,'now'))
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    async def test_concurrent_entries_not_lost(self):
        await asyncio.gather(*(self.db.update_participant(self.gw_id,str(n),True) for n in range(100)))
        import json
        row=await self.db.get_giveaway_by_id(self.gw_id)
        self.assertEqual(len(json.loads(row['participants'])),100)
        await self.db.execute("UPDATE giveaways SET status='completed' WHERE id=?", (self.gw_id,))
        self.assertFalse(await self.db.update_participant(self.gw_id,'101',True))
    async def test_unique_reservation_and_transactional_registration(self):
        results=await asyncio.gather(*(self.db.reserve_winner_job(self.gw_id,'20') for _ in range(10)))
        self.assertEqual(sum(results),1)
        gw=dict(await self.db.get_giveaway_by_id(self.gw_id))
        await self.db.register_winner_channel(gw,'20','345','90')
        job=await self.db.fetchone('SELECT * FROM winner_ticket_jobs WHERE giveaway_id=?',(self.gw_id,))
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE channel_id=?',('345',))
        self.assertEqual(job['state'],'created'); self.assertEqual(ticket['creator_id'],'20')
    async def test_uncertain_job_does_not_blindly_create(self):
        from cogs.giveaways import Giveaways
        from unittest.mock import AsyncMock
        await self.db.reserve_winner_job(self.gw_id,'20')
        gw=dict(await self.db.get_giveaway_by_id(self.gw_id))
        guild=SimpleNamespace(id=1,fetch_channels=AsyncMock(return_value=[]),create_text_channel=AsyncMock())
        bot=SimpleNamespace(db=self.db)
        cog=Giveaways(bot)
        self.assertIsNone(await cog.create_winner_ticket(guild,gw,'20',DEFAULT_CONFIG))
        guild.create_text_channel.assert_not_awaited()
    async def test_uncertain_job_recovers_existing_topic(self):
        from cogs.giveaways import Giveaways
        from unittest.mock import AsyncMock
        await self.db.reserve_winner_job(self.gw_id,'20')
        gw=dict(await self.db.get_giveaway_by_id(self.gw_id))
        channel=SimpleNamespace(id=345, category_id=90, topic=f'giveaway-winner:{self.gw_id}:20')
        guild=SimpleNamespace(id=1, fetch_channels=AsyncMock(return_value=[channel]),create_text_channel=AsyncMock())
        cog=Giveaways(SimpleNamespace(db=self.db))
        self.assertEqual(await cog.create_winner_ticket(guild,gw,'20',DEFAULT_CONFIG),'345')
        self.assertEqual(await cog.create_winner_ticket(guild,gw,'20',DEFAULT_CONFIG),'345')
        guild.create_text_channel.assert_not_awaited()

class CommandRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_registration_payload(self):
        from bot import Bot
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as d:
            b=Bot(); b.db=Database(str(Path(d)/'bot.sqlite3')); b.storage=LocalStorage(d)
            b.tree.sync=AsyncMock(return_value=[])
            await b.setup_hook()
            try:
                commands={c.name:c for c in b.tree.get_commands()}
                self.assertIn('panel', [c.name for c in commands['ticket'].commands])
                self.assertIn('create', [c.name for c in commands['gw'].commands])
                for cmd in commands.values(): cmd.to_dict(b.tree)
            finally:
                await b.close()
    async def test_giveaway_uses_current_channel(self):
        from cogs.giveaways import Giveaways
        from unittest.mock import AsyncMock, patch
        class Member:
            def __init__(self): self.id=5; self.display_name='Host'; self.mention='<@5>'
        class TextChannel:
            def __init__(self, id):
                self.id=id; self.mention=f'<#{id}>'
                self.message=SimpleNamespace(id=11,add_reaction=AsyncMock(),edit=AsyncMock())
                self.send=AsyncMock(return_value=self.message)
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            channel=TextChannel(22); other=TextChannel(33); member=Member()
            guild=SimpleNamespace(id=7,get_channel=lambda _: other)
            interaction=SimpleNamespace(guild=guild,user=member,channel=channel,
                response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
            bot=SimpleNamespace(db=db,storage=LocalStorage(d),log_event=AsyncMock())
            cog=Giveaways(bot); cog._can_manage=lambda *args: True
            with patch('discord.Member',Member), patch('discord.TextChannel',TextChannel):
                await cog.create_giveaway(interaction,'Prize','60',1,confirmed=True)
            channel.send.assert_awaited_once(); other.send.assert_not_awaited()
            interaction.response.defer.assert_awaited_once()
            interaction.followup.send.assert_awaited_once()
            row=await db.fetchone('SELECT * FROM giveaways')
            self.assertEqual(row['channel_id'],'22')
            await db.close()

    async def test_panel_command_posts_and_saves_location(self):
        from cogs.tickets import TicketGroup, Tickets
        from unittest.mock import AsyncMock, patch
        import discord
        class TextChannel:
            def __init__(self):
                self.id=42; self.mention='<#42>'; self.send=AsyncMock(return_value=SimpleNamespace(id=99))
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            channel=TextChannel(); guild=SimpleNamespace(id=7)
            interaction=SimpleNamespace(guild=guild,user=SimpleNamespace(mention='<@1>'),channel=channel,
                response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
            bot=SimpleNamespace(db=db,storage=LocalStorage(d),log_event=AsyncMock())
            cog=Tickets(bot); group=TicketGroup(name='ticket',description='test',cog=cog)
            with patch('discord.TextChannel',TextChannel), patch('cogs.tickets.discord.Member',SimpleNamespace), patch('cogs.tickets.is_manager_plus',return_value=True):
                await group.get_command('panel').callback(group,interaction,discord.app_commands.Choice(name='Support',value='general'))
            self.assertEqual((await load_config(db,'7'))['channels']['general_panel_channel_id'],'42')
            self.assertEqual((await load_config(db,'7'))['tickets']['panel_message_general'],'99')
            channel.send.assert_awaited_once(); interaction.followup.send.assert_awaited_once()
            await db.close()

class RequestedFeaturesTests(unittest.IsolatedAsyncioTestCase):
    async def test_ticket_modal_builds(self):
        from cogs.tickets import TicketModal
        self.assertEqual(len(TicketModal('general', None).to_dict()['components']), 2)
    async def test_role_blacklists_separate_per_guild_and_system(self):
        from core.blacklists import blocked_by_role
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            await db.execute("INSERT INTO role_blacklist VALUES(?,?,?,?,?,?)",('1','ticket','8','x','3','now'))
            member=SimpleNamespace(roles=[SimpleNamespace(id=8)])
            self.assertTrue(await blocked_by_role(db,'1','ticket',member))
            self.assertFalse(await blocked_by_role(db,'1','giveaway',member))
            self.assertFalse(await blocked_by_role(db,'2','ticket',member))
            await db.close()
    async def test_winner_announcement_sends_new_ping_and_clears_reactions(self):
        from cogs.giveaways import Giveaways
        from unittest.mock import AsyncMock
        from copy import deepcopy
        message=SimpleNamespace(edit=AsyncMock(),clear_reactions=AsyncMock())
        channel=SimpleNamespace(fetch_message=AsyncMock(return_value=message),send=AsyncMock())
        guild=SimpleNamespace(get_channel=lambda _:channel)
        cog=Giveaways(SimpleNamespace(db=None))
        cfg=deepcopy(DEFAULT_CONFIG)
        await cog.announce_result(guild,dict(id=1,channel_id='2',message_id='3',host_id='4',prize='Prize'),['5'],cfg)
        message.clear_reactions.assert_awaited_once()
        channel.send.assert_awaited_once()
        self.assertIn('<@5>',channel.send.await_args.args[0])
        self.assertEqual(channel.send.await_args.kwargs['allowed_mentions'].users[0].id,5)
    async def test_config_shows_setting_names_and_values(self):
        from cogs.configuration import build_page_embed
        embed=build_page_embed('tickets',DEFAULT_CONFIG,0)
        self.assertEqual(embed.fields[0].name,'Max tickets per user')
        self.assertEqual(embed.fields[0].value,'1')
    async def test_ticket_modal_open_in_configured_category(self):
        from unittest.mock import AsyncMock, patch
        from cogs.tickets import Tickets
        class Member:
            def __init__(self): self.id=6; self.name='Tester'; self.mention='<@6>'; self.roles=[]
        class Category:
            def __init__(self): self.id=55; self.name='Category'; self.overwrites={}
            def permissions_for(self, _): return SimpleNamespace(view_channel=False)
        class Channel:
            def __init__(self): self.id=77; self.mention='<#77>'; self.send=AsyncMock()
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            cfg=await load_config(db,'1');cfg['channels']['general_ticket_category_id']='55'; await save_config(db,'1',cfg)
            cat=Category(); channel=Channel(); member=Member()
            guild=SimpleNamespace(id=1,default_role=discord.Object(id=1),me=discord.Object(id=99),channels=[],get_channel=lambda _:cat,get_role=lambda _:None,create_text_channel=AsyncMock(return_value=channel))
            interaction=SimpleNamespace(guild=guild,user=member,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
            bot=SimpleNamespace(db=db,storage=LocalStorage(d),log_event=AsyncMock())
            with patch('discord.Member',Member),patch('discord.CategoryChannel',Category):
                await Tickets(bot).handle_ticket_open(interaction,'general','Help','Details')
            guild.create_text_channel.assert_awaited_once()
            self.assertEqual((await db.fetchone('SELECT subject FROM tickets'))['subject'],'Help')
            interaction.followup.send.assert_awaited_once()
            await db.close()

class PermissionsAndDmTests(unittest.IsolatedAsyncioTestCase):
    def members(self):
        guild=SimpleNamespace(owner_id=999, get_member=lambda x: SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        def member(uid,role):
            return SimpleNamespace(id=uid,guild=guild,roles=[SimpleNamespace(id=role)])
        return member(1,10),member(2,20),member(3,30)
    async def test_staff_support_and_giveaway_but_not_staff_reports(self):
        from copy import deepcopy
        from cogs.tickets import can_manage_specific_ticket
        from cogs.giveaways import Giveaways
        cfg=deepcopy(DEFAULT_CONFIG); cfg['roles']['staff_team_role_ids']=['10']; cfg['roles']['manager_role_ids']=['20']
        staff,manager,other=self.members()
        gw=Giveaways(SimpleNamespace(db=None))
        self.assertTrue(can_manage_specific_ticket(staff,cfg,{'ticket_type':'general'}))
        self.assertFalse(can_manage_specific_ticket(staff,cfg,{'ticket_type':'staff_report'}))
        self.assertFalse(can_manage_specific_ticket(staff,cfg,{'ticket_type':'staff_report'},closing=True))
        self.assertTrue(can_manage_specific_ticket(manager,cfg,{'ticket_type':'staff_report'}))
        self.assertFalse(gw._can_manage(staff,cfg,'creator'))
        cfg['roles']['giveaway_creator_role_ids']=['10']
        self.assertTrue(gw._can_manage(staff,cfg,'creator'))
        self.assertFalse(gw._can_manage(staff,cfg,'blacklist_manager'))
        self.assertFalse(gw._can_manage(staff,cfg,'reroll'))
        self.assertTrue(gw._can_manage(manager,cfg,'reroll'))
        self.assertFalse(gw._can_manage(other,cfg,'creator'))
    async def test_blacklist_dm_delivered_and_failure_are_handled(self):
        from unittest.mock import AsyncMock
        import discord
        from core.blacklists import notify_user
        user=SimpleNamespace(id=10,send=AsyncMock())
        guild=SimpleNamespace(name='Example')
        self.assertTrue(await notify_user(user,guild,'ticket','Reason'))
        self.assertIn('opening tickets',user.send.await_args.kwargs['embed'].description)
        response=SimpleNamespace(status=403,reason='Forbidden')
        user.send=AsyncMock(side_effect=discord.Forbidden(response, {'message':'Cannot send messages','code':50007}))
        self.assertFalse(await notify_user(user,guild,'giveaway','Reason'))
    async def test_blacklist_record_remains_after_dm_failure(self):
        from unittest.mock import AsyncMock, patch
        import discord
        from cogs.tickets import Tickets, TicketGroup
        class Member:
            def __init__(self): self.id=1; self.mention='<@1>'
        user=SimpleNamespace(id=2, mention='<@2>')
        guild=SimpleNamespace(id=7,name='Test')
        interaction=SimpleNamespace(guild=guild,user=Member(),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            bot=SimpleNamespace(db=db,storage=LocalStorage(d),log_event=AsyncMock())
            cog=Tickets(bot); cog._can_manage_ticket_blacklist=lambda *args: True
            group=TicketGroup(name='ticket',description='test',cog=cog)
            blacklist=group.get_command('blacklist')
            with patch('discord.Member',Member), patch('cogs.tickets.notify_user',AsyncMock(return_value=False)):
                await blacklist.get_command('add').callback(blacklist,interaction,user,'Test reason',None)
            row=await db.fetchone('SELECT user_id FROM ticket_blacklist WHERE guild_id=?',('7',))
            self.assertEqual(row['user_id'],'2')
            self.assertIn('DM failed',interaction.followup.send.await_args.args[0])
            await db.close()

class TicketFlowRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_claim_levels_and_report_restrictions(self):
        from copy import deepcopy
        from cogs.tickets import can_claim_ticket
        cfg=deepcopy(DEFAULT_CONFIG); cfg['roles']['staff_team_role_ids']=['10']; cfg['roles']['high_staff_role_ids']=['20']; cfg['roles']['manager_role_ids']=['30']; cfg['roles']['ticket_manager_role_ids']=['40']
        guild=SimpleNamespace(owner_id=99,get_member=lambda uid: SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        def member(role): return SimpleNamespace(id=role,guild=guild,roles=[SimpleNamespace(id=role)])
        self.assertTrue(can_claim_ticket(member(10),cfg,{'ticket_type':'general'}))
        for role in (20,30,40): self.assertTrue(can_claim_ticket(member(role),cfg,{'ticket_type':'general'}))
        self.assertFalse(can_claim_ticket(member(20),cfg,{'ticket_type':'staff_report'}))
        self.assertTrue(can_claim_ticket(member(30),cfg,{'ticket_type':'staff_report'}))
    async def test_persistent_ticket_buttons(self):
        from cogs.tickets import OpenTicketView, ClosedTicketView
        open_view=OpenTicketView(None); closed_view=ClosedTicketView(None)
        self.assertTrue(open_view.is_persistent()); self.assertTrue(closed_view.is_persistent())
        self.assertEqual({x.custom_id for x in open_view.children},{'ticket:request-close','ticket:claim','ticket:close'})
        self.assertEqual({x.custom_id for x in closed_view.children},{'ticket:delete','ticket:reopen'})
    async def test_default_ticket_name_and_old_default_migration(self):
        with tempfile.TemporaryDirectory() as d:
            db=Database(str(Path(d)/'bot.sqlite3')); await db.init()
            self.assertEqual((await load_config(db,'1'))['tickets']['ticket_name_format'],'{user_name}')
            await db.set_config('2',{'tickets':{'ticket_name_format':'support-{user_id}'}})
            self.assertEqual((await load_config(db,'2'))['tickets']['ticket_name_format'],'{user_name}')
            await db.set_config('3',{'tickets':{'ticket_name_format':'help-{user_id}'}})
            self.assertEqual((await load_config(db,'3'))['tickets']['ticket_name_format'],'help-{user_id}')
            await db.close()
    async def test_close_transcript_dm_has_embed_and_attachment(self):
        from unittest.mock import AsyncMock
        from cogs.tickets import Tickets
        with tempfile.TemporaryDirectory() as d:
            member=SimpleNamespace(send=AsyncMock()); guild=SimpleNamespace(name='Test Server',me=None,get_member=lambda uid:member)
            class Channel:
                name='ticket-test'; id=123
                def __init__(self): self.guild=guild
                async def history(self, **kwargs):
                    if False: yield None
            storage=LocalStorage(d); await storage.init()
            cog=Tickets(SimpleNamespace(db=None,storage=storage))
            ticket={'id':1,'ticket_type':'general','creator_id':'2','created_at':'now'}
            text,path,status=await cog.generate_transcript(ticket,Channel(),send_dm=True,closed_notice=True)
            self.assertEqual(status,'delivered')
            self.assertEqual(member.send.await_args.kwargs['embed'].title,'🔒 Your ticket was closed')
            self.assertIn('file',member.send.await_args.kwargs)
