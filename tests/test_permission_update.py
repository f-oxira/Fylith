import os, unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.checks import is_high_staff_plus
from cogs.giveaways import Giveaways
from cogs.tickets import Tickets, TicketGroup

class PermissionUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setup_member(self, pos):
        low=SimpleNamespace(id=11, position=1); high=SimpleNamespace(id=22, position=5); manager=SimpleNamespace(id=33, position=10)
        role=SimpleNamespace(id=100+pos,position=pos)
        guild=SimpleNamespace(id=1,owner_id=999,roles=[low,high,manager,role],get_role=lambda n:{11:low,22:high,33:manager}.get(n),get_member=lambda _: SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        return SimpleNamespace(id=5,guild=guild,roles=[role]), {'roles':{'high_staff_role_ids':['22'],'manager_role_ids':['33']}}
    def test_high_staff_hierarchy_for_both_blacklists(self):
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            member,cfg=self.setup_member(2)
            self.assertFalse(is_high_staff_plus(member,cfg))
            self.assertFalse(Tickets._can_manage_ticket_blacklist(None,member,cfg))
            self.assertFalse(Giveaways._can_manage(None,member,cfg,'blacklist_manager'))
            member,cfg=self.setup_member(6)
            self.assertTrue(Tickets._can_manage_ticket_blacklist(None,member,cfg))
            self.assertTrue(Giveaways._can_manage(None,member,cfg,'blacklist_manager'))
    async def test_panel_denies_non_manager(self):
        member,cfg=self.setup_member(2)
        cog=SimpleNamespace(db=SimpleNamespace()); group=TicketGroup(name='ticket',description='test',cog=cog)
        inter=SimpleNamespace(guild=member.guild,user=member,response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value=cfg)),patch.dict(os.environ,{'BOT_OPERATOR_IDS':''}):
            await group.get_command('panel').callback(group,inter,SimpleNamespace(value='general'))
        self.assertIn('Manager+',inter.response.send_message.await_args.args[0])
