import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from core.database import Database, now_iso
from cogs.staff import StaffGroup, WeeklyGroup, tier
from cogs.giveaways import GiveawayGroup, Giveaways

class StaffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db.sqlite')); await self.db.init()
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    async def ticket(self, guild, channel, creator, closer):
        await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,closed_by,created_at) VALUES(?,?,?,?,?,?,?)",(guild,channel,'general',creator,'closed',closer,now_iso()))
    async def giveaway(self,guild,host,message):
        await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,message_id,duration,winner_count,created_at) VALUES(?,?,?,?,?,?,?)", (guild,'Prize',host,message,60,1,now_iso()))
    async def test_manual_reset_preserves_totals_and_guild_isolation(self):
        await self.ticket('1','101','3','5'); await self.giveaway('1','5','102'); await self.giveaway('2','5','103')
        await self.ticket('1','104','5','5') # creator closure is not staff credit
        before=(await self.db.staff_activity('1','999'))[0]
        self.assertEqual((before['weekly_tickets'],before['weekly_giveaways']),(1,1))
        await self.db.reset_staff_weekly('1')
        await self.ticket('1','105','4','5'); await self.giveaway('1','5','106')
        row=(await self.db.staff_activity('1','999'))[0]
        self.assertEqual((row['weekly_tickets'],row['weekly_giveaways'],row['total_tickets'],row['total_giveaways']),(1,1,2,2))
        other=(await self.db.staff_activity('2','999'))[0]; self.assertEqual(other['weekly_giveaways'],1)
        await self.db.close(); await self.db.init()
        self.assertEqual((await self.db.staff_activity('1','999'))[0]['weekly_tickets'],1)
    async def test_old_history_baselined_only_once(self):
        await self.ticket('1','101','3','5'); await self.giveaway('1','5','102')
        await self.db.execute("DELETE FROM staff_meta WHERE key='weekly_initialized'")
        await self.db.close(); await self.db.init()
        row=(await self.db.staff_activity('1','999'))[0]
        self.assertEqual((row['weekly_tickets'],row['weekly_giveaways'],row['total_tickets'],row['total_giveaways']),(0,0,1,1))
        await self.giveaway('1','5','103'); await self.db.close(); await self.db.init()
        self.assertEqual((await self.db.staff_activity('1','999'))[0]['weekly_giveaways'],1)
    async def test_bot_not_ranked(self):
        await self.ticket('1','101','3','999'); self.assertEqual(await self.db.staff_activity('1','999'),[])
    def test_command_shapes_and_host_removed(self):
        staff=StaffGroup(SimpleNamespace()); self.assertEqual({c.name for c in staff.get_command('lb').commands},{'weekly','total','tickets','gw'})
        self.assertIn('help',[c.name for c in staff.commands]); self.assertIn('reset',[c.name for c in WeeklyGroup(None).commands])
        gw=GiveawayGroup(name='gw',description='gw')
        self.assertNotIn('host',[p.name for p in gw.get_command('create').parameters])
        self.assertFalse(hasattr(Giveaways, 'gwcreate'))
    def test_role_tiers(self):
        cfg={'roles':{'manager_role_ids':['3'],'high_staff_role_ids':['2'],'staff_team_role_ids':['1']}}
        guild=SimpleNamespace(owner_id=99,get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        member=SimpleNamespace(id=10,guild=guild,roles=[SimpleNamespace(id=1)])
        self.assertEqual(tier(member,cfg),'staff'); member.roles.append(SimpleNamespace(id=2)); self.assertEqual(tier(member,cfg),'high')
        member.roles.append(SimpleNamespace(id=3)); self.assertEqual(tier(member,cfg),'manager')

class StaffPermissions(unittest.IsolatedAsyncioTestCase):
    async def test_weekly_reset_denies_high_staff(self):
        from cogs.staff import WeeklyGroup
        user=SimpleNamespace(id=5,roles=[SimpleNamespace(id=2)])
        guild=SimpleNamespace(id=1,owner_id=100,get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        user.guild=guild
        bot=SimpleNamespace(db=SimpleNamespace(reset_staff_weekly=AsyncMock()))
        interaction=SimpleNamespace(guild=guild,user=user,response=SimpleNamespace(send_message=AsyncMock()))
        cfg={'roles':{'manager_role_ids':['3'],'high_staff_role_ids':['2'],'staff_team_role_ids':['1']}}
        with patch('cogs.staff.discord.Member',SimpleNamespace), patch('cogs.staff.load_config',AsyncMock(return_value=cfg)):
            group=WeeklyGroup(bot)
            await group.get_command('reset').callback(group,interaction)
        bot.db.reset_staff_weekly.assert_not_awaited()
        self.assertIn('Only Manager+',interaction.response.send_message.await_args.args[0])
    async def test_normal_staff_cannot_view_leaderboard(self):
        group=StaffGroup(SimpleNamespace(db=SimpleNamespace()))
        member=SimpleNamespace(id=5,roles=[SimpleNamespace(id=1)])
        guild=SimpleNamespace(id=1,owner_id=100,get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        member.guild=guild
        interaction=SimpleNamespace(guild=guild,user=member,response=SimpleNamespace(send_message=AsyncMock()))
        cfg={'roles':{'manager_role_ids':['3'],'high_staff_role_ids':['2'],'staff_team_role_ids':['1']}}
        with patch('cogs.staff.discord.Member',SimpleNamespace), patch('cogs.staff.load_config',AsyncMock(return_value=cfg)):
            await group.get_command('lb').show(interaction,'weekly')
        self.assertIn('Only Manager+',interaction.response.send_message.await_args.args[0])

class StaffHelpPermissions(unittest.IsolatedAsyncioTestCase):
    async def test_staff_help_is_available_to_each_configured_staff_tier(self):
        cfg = {'roles': {'manager_role_ids': ['3'], 'high_staff_role_ids': ['2'], 'staff_team_role_ids': ['1']}}
        staff = SimpleNamespace(id=5, roles=[SimpleNamespace(id=1)], guild_permissions=SimpleNamespace(administrator=False))
        high_staff = SimpleNamespace(id=6, roles=[SimpleNamespace(id=2)], guild_permissions=SimpleNamespace(administrator=False))
        manager = SimpleNamespace(id=7, roles=[SimpleNamespace(id=3)], guild_permissions=SimpleNamespace(administrator=False))
        admin = SimpleNamespace(id=8, roles=[], guild_permissions=SimpleNamespace(administrator=True))
        outsider = SimpleNamespace(id=9, roles=[], guild_permissions=SimpleNamespace(administrator=False))
        users = {member.id: member for member in (staff, high_staff, manager, admin, outsider)}
        guild = SimpleNamespace(id=1, owner_id=99, get_member=lambda user_id: users.get(user_id))
        for member in users.values():
            member.guild = guild
        group = StaffGroup(SimpleNamespace(db=SimpleNamespace()))

        for member in (staff, high_staff, manager, admin):
            interaction = SimpleNamespace(guild=guild, user=member, response=SimpleNamespace(send_message=AsyncMock()))
            with patch('cogs.staff.discord.Member', SimpleNamespace), patch('cogs.staff.load_config', AsyncMock(return_value=cfg)):
                await group.get_command('help').callback(group, interaction)
            self.assertIn('Staff help', interaction.response.send_message.await_args.kwargs['embed'].title)

        interaction = SimpleNamespace(guild=guild, user=outsider, response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.staff.discord.Member', SimpleNamespace), patch('cogs.staff.load_config', AsyncMock(return_value=cfg)):
            await group.get_command('help').callback(group, interaction)
        self.assertIn('configured Staff', interaction.response.send_message.await_args.args[0])
