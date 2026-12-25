import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from core.checks import can_manage_exact_config
from cogs.admin_activity import AdminGroup
from cogs.configuration import ConfigDashboard

class Role:
    def __init__(self,id,pos): self.id=id;self.position=pos
class Member:
    def __init__(self,id,guild,roles,admin=False): self.id=id;self.guild=guild;self.roles=roles;self.guild_permissions=SimpleNamespace(administrator=admin);self.bot=False
class V18Tests(unittest.IsolatedAsyncioTestCase):
    async def test_role_authorization(self):
        high=Role(2,2);manager=Role(3,4);above=Role(4,5)
        guild=SimpleNamespace(id=1,owner_id=999,roles=[high,manager,above],get_role=lambda id:{2:high,3:manager,4:above}.get(id))
        cfg={'roles':{'manager_role_ids':['3'],'high_staff_role_ids':['2'],'staff_team_role_ids':[]}}
        bot=SimpleNamespace(db=None)
        for member,expected in [(Member(10,guild,[high]),False),(Member(11,guild,[manager]),True),(Member(12,guild,[above]),False)]:
            guild.get_member=lambda _:member
            with patch('core.checks.discord.Member',Member),patch('core.config_store.load_config',AsyncMock(return_value=cfg)):
                self.assertEqual(await can_manage_exact_config(bot,SimpleNamespace(guild=guild,user=member)),expected)
    async def test_admin_denies_high_staff(self):
        bot=SimpleNamespace(db=None,user=SimpleNamespace(id=100));group=AdminGroup(bot).get_command('add')
        m=SimpleNamespace(id=2);inter=SimpleNamespace(guild=SimpleNamespace(id=1),user=m,response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.admin_activity.discord.Member',SimpleNamespace),patch('cogs.admin_activity.load_config',AsyncMock(return_value={})),patch('cogs.admin_activity.tier',return_value='high'):
            await group.apply(inter,SimpleNamespace(bot=False),1,'tickets')
        self.assertIn('Only Manager+',inter.response.send_message.await_args.args[0])
    async def test_hidden_by_default(self):
        self.assertEqual(AdminGroup(SimpleNamespace()).default_permissions.value,0)
        self.assertIsNone(ConfigDashboard.ConfigGroup(None).default_permissions)
