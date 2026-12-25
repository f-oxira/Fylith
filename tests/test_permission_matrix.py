"""Offline permission regression matrix. Does not simulate Discord visibility."""
import os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from core.config_store import load_config,save_config
from cogs.staff import StaffGroup
from cogs.tickets import Tickets
from cogs.staff_directory import StaffDirectory
from cogs.giveaways import Giveaways

class PermissionMatrix(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.everyone=SimpleNamespace(id=1,position=0);self.staff=SimpleNamespace(id=2,position=1);self.high=SimpleNamespace(id=3,position=2);self.manager=SimpleNamespace(id=4,position=3);self.above=SimpleNamespace(id=5,position=4)
        roles={r.id:r for r in (self.everyone,self.staff,self.high,self.manager,self.above)}
        self.guild=SimpleNamespace(id=100,chunked=True,owner_id=999,roles=list(roles.values()),get_role=lambda n:roles.get(n),get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        cfg=await load_config(self.db,'100');cfg['roles']['staff_team_role_ids']=['2'];cfg['roles']['high_staff_role_ids']=['3'];cfg['roles']['manager_role_ids']=['4'];await save_config(self.db,'100',cfg);self.cfg=cfg
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=800),storage=SimpleNamespace(sync_database=AsyncMock()))
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    def interaction(self,role):
        user=SimpleNamespace(id=200,roles=[role],guild=self.guild,guild_permissions=SimpleNamespace(administrator=False))
        return SimpleNamespace(guild=self.guild,user=user,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def test_leaderboard_denies_staff_and_high(self):
        group=StaffGroup(self.bot)
        with patch('cogs.staff.discord.Member',SimpleNamespace),patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            for role in (self.staff,self.high):
                i=self.interaction(role);await group.get_command('lb').show(i,'weekly');i.response.send_message.assert_awaited_once();i.response.defer.assert_not_awaited()
            for role in (self.manager,self.above):
                i=self.interaction(role);await group.get_command('lb').show(i,'weekly');i.response.defer.assert_awaited_once();i.followup.send.assert_awaited_once()
    async def test_stats_and_staff_list_post_deny_high(self):
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.staff_directory.discord.Member',SimpleNamespace),patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            i=self.interaction(self.high);cog=Tickets(self.bot)
            await Tickets.staffstats.callback(cog,i,None)
            self.assertIn('Manager+',i.response.send_message.await_args.args[0])
            i=self.interaction(self.high);await StaffDirectory(self.bot).post(i,'rewards')
            self.assertIn('Manager+',i.response.send_message.await_args.args[0])
    async def test_giveaway_manager_plus_and_blacklist_high_plus(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            for role in (self.manager,self.above):
                member=self.interaction(role).user
                self.assertTrue(Giveaways._can_manage(None,member,self.cfg,'end'))
                self.assertTrue(Giveaways._can_manage(None,member,self.cfg,'blacklist_manager'))
            self.assertFalse(Giveaways._can_manage(None,self.interaction(self.staff).user,self.cfg,'blacklist_manager'))
            self.assertTrue(Giveaways._can_manage(None,self.interaction(self.high).user,self.cfg,'blacklist_manager'))
    async def test_superuser_has_shared_staff_access_but_not_loa_privacy(self):
        from cogs.tickets import can_manage_ticket
        from cogs.staff import tier
        from cogs.loa import manager as loa_manager
        i=self.interaction(self.staff);i.user.id=42;i.user.guild_permissions=SimpleNamespace(administrator=False)
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.loa.discord.Member',SimpleNamespace):
            self.assertTrue(can_manage_ticket(i.user,self.cfg))
            self.assertEqual(tier(i.user,self.cfg),'admin')
            self.assertFalse(await loa_manager(i,self.db))
    async def test_ticket_info_is_not_available_to_unrelated_members(self):
        from cogs.tickets import TicketGroup
        group=TicketGroup(name='ticket',description='tickets',cog=SimpleNamespace(db=self.db,_ticket_or_error=AsyncMock(return_value=({'ticket_type':'general','creator_id':'999'},self.guild,SimpleNamespace()))))
        i=self.interaction(self.everyone)
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            await group.get_command('info').callback(group,i)
        self.assertIn('permission',i.response.send_message.await_args.args[0])
    async def test_config_sync_denies_high_staff_and_accepts_manager(self):
        from cogs.configuration import ConfigDashboard
        bot=SimpleNamespace(db=self.db,tree=SimpleNamespace(sync=AsyncMock(return_value=[])),sync_global_commands=AsyncMock(return_value=[]),sync_guild_commands=AsyncMock(return_value=True))
        group=ConfigDashboard.ConfigGroup(SimpleNamespace(bot=bot))
        with patch('core.checks.discord.Member',SimpleNamespace),patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            i=self.interaction(self.high);await group.get_command('sync').callback(group,i)
            i.response.send_message.assert_awaited_once();bot.tree.sync.assert_not_awaited()
            i=self.interaction(self.manager);await group.get_command('sync').callback(group,i)
            bot.sync_global_commands.assert_awaited_once();bot.tree.sync.assert_not_awaited();i.followup.send.assert_awaited_once()
    async def test_ticket_category_configuration_requires_manager(self):
        from cogs.ticket_categories import TicketCategoriesGroup
        group=TicketCategoriesGroup(self.bot);category=SimpleNamespace(id=90,name='Tickets')
        sub=group.get_command('category')
        with patch('core.checks.discord.Member',SimpleNamespace),patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            i=self.interaction(self.high);await sub.get_command('add').callback(sub,i,category)
            self.assertIn('Manager+',i.response.send_message.await_args.args[0])
            i=self.interaction(self.manager);await sub.get_command('add').callback(sub,i,category)
            self.assertIn('90',(await load_config(self.db,'100'))['channels']['ticket_move_category_ids'])
