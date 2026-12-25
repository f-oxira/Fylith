import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.staff import StaffGroup, staff_list_tier
from cogs.staff_directory import build_staff_embed
from cogs.tickets import Tickets
from core.config_store import load_config, save_config
from core.database import Database, now_iso
from core.ticket_permissions import category_ticket_overwrites, grant_ticket_access


class Role:
    def __init__(self, ident, position=0):
        self.id, self.position = ident, position
        self.permissions = SimpleNamespace(administrator=False)


class Member:
    def __init__(self, ident, roles=(), bot=False):
        self.id, self.roles, self.bot = ident, list(roles), bot
        self.name = self.display_name = f'user{ident}'
        self.mention = f'<@{ident}>'
        self.guild_permissions = SimpleNamespace(administrator=False)


class Category:
    def __init__(self, ident, overwrites, public=False):
        self.id, self.overwrites, self.public = ident, overwrites, public
        self.visible = set()
    def permissions_for(self, subject):
        return SimpleNamespace(view_channel=self.public if subject.id == 1 else subject.id in self.visible)


class PermissionSnapshots(unittest.TestCase):
    def test_copy_keeps_all_bits_and_does_not_mutate_parent(self):
        default, staff, me, opener = Role(1), Role(10), Member(99), Member(5)
        parent = {default:discord.PermissionOverwrite(view_channel=False, send_messages=False),
                  staff:discord.PermissionOverwrite(view_channel=True, send_messages=False, attach_files=True)}
        category = Category(40,parent)
        guild = SimpleNamespace(default_role=default, get_role=lambda _:None)
        before = {key:ow.pair() for key,ow in parent.items()}
        with patch('discord.Role',Role):
            result = category_ticket_overwrites(guild,category)
            grant_ticket_access(result,opener,view_channel=True,send_messages=True)
            grant_ticket_access(result,me,view_channel=True,send_messages=True)
        self.assertEqual(result[staff].pair(), before[staff])
        result[staff].send_messages = True
        self.assertFalse(parent[staff].send_messages)
        self.assertEqual(parent[default].pair(),before[default])
        self.assertTrue(result[opener].view_channel)
        self.assertFalse(result[default].view_channel)
    def test_public_category_refused(self):
        default = Role(1)
        with self.assertRaises(ValueError):
            category_ticket_overwrites(SimpleNamespace(default_role=default),Category(4,{},public=True))
    def test_uncached_role_does_not_become_member_overwrite(self):
        default = Role(1)
        ghost = discord.Object(500,type=discord.Role)
        category = Category(2,{ghost:discord.PermissionOverwrite(view_channel=True)})
        with self.assertRaises(ValueError):
            category_ticket_overwrites(SimpleNamespace(default_role=default,get_role=lambda _:None),category)
    def test_existing_member_overwrite_is_merged_with_object(self):
        category_member=Member(5)
        overwrites={category_member:discord.PermissionOverwrite(view_channel=False,manage_messages=True)}
        with patch('discord.Role',Role):
            grant_ticket_access(overwrites,discord.Object(5),view_channel=True,send_messages=True)
        self.assertEqual(len(overwrites),1)
        self.assertTrue(next(iter(overwrites.values())).manage_messages)
        self.assertTrue(next(iter(overwrites.values())).view_channel)


class StaffEligibility(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.staff,self.high,self.manager,self.unrelated = Role(10,1),Role(20,2),Role(30,3),Role(40,99)
        self.active=Member(2,[self.staff,self.unrelated]);self.manager_member=Member(3,[self.manager]);self.former=Member(4,[self.unrelated]);self.botmember=Member(8,[self.staff],bot=True)
        self.members={m.id:m for m in (self.active,self.manager_member,self.former,self.botmember)}
        self.guild=SimpleNamespace(id=1,chunked=True,get_member=self.members.get,members=list(self.members.values()))
        self.cfg=await load_config(self.db,'1');self.cfg['roles']['staff_team_role_ids']=['10'];self.cfg['roles']['high_staff_role_ids']=['20'];self.cfg['roles']['manager_role_ids']=['30'];await save_config(self.db,'1',self.cfg)
        for ident,points in [(2,1),(3,2),(4,100),(5,200),(8,50)]:
            await self.db.adjust_staff_activity('1',str(ident),'3','tickets',points,'99')
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_reward_tiers_use_held_configured_roles_not_unrelated_position(self):
        self.assertEqual(staff_list_tier(self.active,self.cfg,self.guild),'Staff')
        self.assertEqual(staff_list_tier(self.manager_member,self.cfg,self.guild),'Manager+')
        self.assertIsNone(staff_list_tier(self.former,self.cfg,self.guild))
        fields={x.name:x.value for x in build_staff_embed(self.guild,self.cfg,'rewards').fields}
        self.assertIn('<@2>',fields['Staff']);self.assertNotIn('<@2>',fields['Manager+'])
        self.assertNotIn('<@4>',str(fields))
    async def test_all_leaderboard_modes_filter_current_roles_without_deleting_history(self):
        group=StaffGroup(SimpleNamespace(db=self.db,user=SimpleNamespace(id=99))).get_command('lb')
        inter=SimpleNamespace(guild=self.guild,user=self.manager_member,response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.staff.discord.Member',Member),patch('cogs.staff.tier',return_value='manager'):
            for period in ('weekly','total'):
                for metric in ('combined','tickets','giveaways'):
                    await group.show(inter,period,metric)
                    text=inter.followup.send.await_args.kwargs['embed'].description
                    self.assertNotIn('<@4>',text);self.assertNotIn('<@5>',text);self.assertNotIn('<@8>',text)
                    if metric != 'giveaways':
                        self.assertIn('<@2>',text);self.assertIn('<@3>',text)
            self.active.roles=[self.unrelated]
            await group.show(inter,'total','tickets')
            self.assertNotIn('<@2>',inter.followup.send.await_args.kwargs['embed'].description)
            self.active.roles=[self.staff]
            await group.show(inter,'total','tickets')
            self.assertIn('<@2>',inter.followup.send.await_args.kwargs['embed'].description)
        rows=await self.db.staff_activity('1','99')
        self.assertEqual(next(row['total_tickets'] for row in rows if row['user_id']=='4'),100)
    async def test_chunk_failure_never_shows_unverified_rows(self):
        self.guild.chunked=False
        self.guild.chunk=AsyncMock(side_effect=discord.ClientException('missing intent'))
        group=StaffGroup(SimpleNamespace(db=self.db,user=SimpleNamespace(id=99))).get_command('lb')
        inter=SimpleNamespace(guild=self.guild,user=self.manager_member,response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.staff.discord.Member',Member),patch('cogs.staff.tier',return_value='manager'):
            await group.show(inter,'total')
        self.assertIn('Could not verify',inter.followup.send.await_args.args[0])
        self.assertTrue(inter.followup.send.await_args.kwargs['ephemeral'])


class TicketCreation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.everyone,self.staff,self.manager=Role(1),Role(10),Role(30,5)
        self.opener,self.me=Member(5),Member(99,bot=True)
        self.category=Category(40,{self.everyone:discord.PermissionOverwrite(view_channel=False),self.staff:discord.PermissionOverwrite(view_channel=True,send_messages=False)})
        self.channel=SimpleNamespace(id=70,mention='<#70>',send=AsyncMock())
        self.guild=SimpleNamespace(id=1,owner_id=3,default_role=self.everyone,me=self.me,roles=[self.everyone,self.staff,self.manager],members=[self.opener,self.me],chunked=True,channels=[],get_channel=lambda _:self.category,get_role=lambda n:{1:self.everyone,10:self.staff,30:self.manager}.get(n),get_member=lambda n:{5:self.opener,99:self.me}.get(n),create_text_channel=AsyncMock(return_value=self.channel))
        self.opener.guild=self.me.guild=self.guild
        cfg=await load_config(self.db,'1');cfg['channels']['general_ticket_category_id']='40';cfg['channels']['staff_report_category_id']='41';cfg['roles']['staff_team_role_ids']=['10'];cfg['roles']['manager_role_ids']=['30'];await save_config(self.db,'1',cfg)
        self.bot=SimpleNamespace(db=self.db,log_event=AsyncMock(),storage=SimpleNamespace(sync_database=AsyncMock()))
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    def interaction(self):return SimpleNamespace(guild=self.guild,user=self.opener,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def open(self,kind='general'):
        inter=self.interaction()
        with patch('discord.Role',Role),patch('discord.Member',Member),patch('discord.CategoryChannel',Category),patch('cogs.tickets.unique_channel_name',AsyncMock(return_value='help')):
            await Tickets(self.bot).handle_ticket_open(inter,kind,'Help','Details')
        return inter
    async def test_general_copies_category_and_adds_only_opener_bot(self):
        await self.open()
        ow=self.guild.create_text_channel.await_args.kwargs['overwrites']
        self.assertFalse(ow[self.everyone].view_channel);self.assertTrue(ow[self.opener].view_channel)
        self.assertFalse(ow[self.staff].send_messages);self.assertTrue(ow[self.me].send_messages)
        self.assertNotIn(self.manager,ow)
        self.assertEqual((await self.db.fetchone('SELECT count(*) n FROM tickets'))['n'],1)
    async def test_public_category_prevents_creation(self):
        self.category.public=True
        inter=await self.open()
        self.guild.create_text_channel.assert_not_awaited()
        self.assertIn('visible to everyone',inter.followup.send.await_args.args[0])
    async def test_private_report_copies_manager_and_adds_only_reporter(self):
        self.category.id=41
        self.category.overwrites.pop(self.staff)
        self.category.overwrites[self.manager]=discord.PermissionOverwrite(view_channel=True,send_messages=True)
        self.category.visible={30}
        await self.open('staff_report')
        self.guild.create_text_channel.assert_awaited_once()
        ow=self.guild.create_text_channel.await_args.kwargs['overwrites']
        self.assertTrue(ow[self.manager].view_channel)
        self.assertTrue(ow[self.opener].view_channel)
        self.assertNotIn(self.staff,ow)
    async def test_report_rechecks_if_category_changes_during_name_lookup(self):
        self.category.id=41
        self.category.overwrites.pop(self.staff)
        async def changed(*_):
            self.category.visible={10}
            self.category.overwrites[self.staff]=discord.PermissionOverwrite(view_channel=True)
            return 'help'
        inter=self.interaction()
        with patch('discord.Role',Role),patch('discord.Member',Member),patch('discord.CategoryChannel',Category),patch('cogs.tickets.unique_channel_name',AsyncMock(side_effect=changed)):
            await Tickets(self.bot).handle_ticket_open(inter,'staff_report','Help','Details')
        self.guild.create_text_channel.assert_not_awaited()
        self.assertIn('non-manager role',inter.followup.send.await_args.args[0])
    async def test_report_rejects_nonmanager_and_unknown_member_overwrites(self):
        self.category.id=41
        self.staff.position=10  # even above Manager, this is explicitly Staff
        self.category.visible={10}
        inter=await self.open('staff_report')
        self.assertIn('non-manager role',inter.followup.send.await_args.args[0])
        self.guild.create_text_channel.assert_not_awaited()
        self.category.visible=set()
        self.category.overwrites.pop(self.staff)
        self.category.overwrites[Member(555)]=discord.PermissionOverwrite(view_channel=True)
        inter=await self.open('staff_report')
        self.assertIn('non-manager member access',inter.followup.send.await_args.args[0])
        self.guild.create_text_channel.assert_not_awaited()

class WinnerCategory(unittest.IsolatedAsyncioTestCase):
    async def run_creation(self, public=False):
        from cogs.giveaways import Giveaways
        default, staff, extra, high = Role(1), Role(10), Role(11), Role(20)
        botmember, ordinary, winner, host = Member(99,bot=True),Member(6,[extra]),Member(7),Member(5)
        parent={default:discord.PermissionOverwrite(view_channel=False),
                staff:discord.PermissionOverwrite(view_channel=True,send_messages=True),
                extra:discord.PermissionOverwrite(view_channel=True,send_messages=True),
                high:discord.PermissionOverwrite(view_channel=True,send_messages=True),
                ordinary:discord.PermissionOverwrite(view_channel=True,send_messages=True,attach_files=True)}
        category=Category(40,parent,public);category.visible={10,11,20,6}
        channel=SimpleNamespace(id=70,category_id=40,name='winner',mention='<#70>',send=AsyncMock(return_value=SimpleNamespace(id=80)))
        members={m.id:m for m in (botmember,ordinary,winner,host)}
        guild=SimpleNamespace(id=1,default_role=default,me=botmember,roles=[default,staff,extra,high],members=list(members.values()),chunked=True,
                get_channel=lambda _:category,get_role=lambda n:{1:default,10:staff,11:extra,20:high}.get(n),get_member=members.get,
                create_text_channel=AsyncMock(return_value=channel))
        db=SimpleNamespace(get_giveaway_by_id=AsyncMock(return_value={'winner_tickets':'{}'}),reserve_winner_job=AsyncMock(return_value=True),fetchone=AsyncMock(return_value=None),execute=AsyncMock(),register_winner_channel=AsyncMock(),set_winner_message_id=AsyncMock())
        bot=SimpleNamespace(db=db,log_event=AsyncMock(),storage=SimpleNamespace(sync_database=AsyncMock()))
        cfg={'channels':{'winner_ticket_category_id':'40','general_ticket_category_id':None,'staff_report_category_id':None},
             'roles':{'staff_team_role_ids':['10'],'high_staff_role_ids':['20'],'ticket_manager_role_ids':[],'ticket_close_role_ids':[]}}
        gw={'id':90,'host_id':'5','host_name':'Host','prize':'Prize','winner_count':1}
        with patch('discord.Role',Role),patch('discord.CategoryChannel',Category),patch('cogs.giveaways.load_config',AsyncMock(return_value=cfg)),patch('cogs.giveaways.winner_high_roles',return_value=[high]),patch('cogs.giveaways.unique_channel_name',AsyncMock(return_value='winner')):
            result=await Giveaways(bot)._create_winner_ticket_locked(guild,gw,'7',cfg)
        return result,guild,db,parent,category,ordinary,staff,extra,high

    async def test_winner_copies_category_and_preserves_claim_safeguards(self):
        result,guild,db,parent,category,ordinary,staff,extra,high=await self.run_creation()
        self.assertEqual(result,'70')
        ow=guild.create_text_channel.await_args.kwargs['overwrites']
        self.assertFalse(ow[staff].send_messages)
        self.assertFalse(ow[extra].send_messages)
        self.assertFalse(ow[ordinary].send_messages)
        self.assertTrue(ow[ordinary].attach_files)
        self.assertTrue(ow[high].send_messages)
        self.assertTrue(ow[discord.Object(7)].view_channel)
        self.assertTrue(ow[discord.Object(5)].send_messages)
        self.assertTrue(parent[ordinary].send_messages)
        self.assertTrue(parent[extra].send_messages)
    async def test_public_winner_category_is_refused_before_channel_creation(self):
        result,guild,db,*_=await self.run_creation(public=True)
        self.assertIsNone(result);guild.create_text_channel.assert_not_awaited()
        self.assertTrue(any('DELETE FROM winner_ticket_jobs' in call.args[0] for call in db.execute.await_args_list))
