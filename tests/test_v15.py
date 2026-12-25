import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs.staff import staff_list_tier
from cogs.staff_directory import build_staff_embed
from bot import Bot

class R:
    def __init__(self,id,position): self.id=id; self.position=position
class V15Tests(unittest.IsolatedAsyncioTestCase):
    async def test_hierarchy_groups_and_deduplicates(self):
        roles={i:R(i,p) for i,p in [(1,1),(2,3),(3,6),(4,5),(5,8)]}
        cfg={'roles':{'staff_team_role_ids':['1'],'high_staff_role_ids':['2'],'manager_role_ids':['3']}}
        guild=SimpleNamespace(get_role=roles.get,chunked=True,id=123)
        def member(id,rs): return SimpleNamespace(id=id,roles=[roles[x] for x in rs],bot=False,mention=f'<@{id}>',display_name=str(id),guild=guild)
        low=member(10,[1,2]);middle=member(11,[1,4]);top=member(12,[1,2,5]);higher=member(13,[2,4,5])
        self.assertEqual(staff_list_tier(middle,cfg,guild),'Staff')
        self.assertEqual(staff_list_tier(top,cfg,guild),'High Staff')
        guild.members=[low,middle,top,higher,top]
        embed=build_staff_embed(guild,cfg,'rewards')
        values={f.name:f.value for f in embed.fields}
        self.assertEqual(values['High Staff'].count('<@12>'),1)
        self.assertNotIn('<@12>',values['Manager+'])
        self.assertIn('<@11>',values['Staff'])
    async def test_guild_admin_registered_on_sync(self):
        tree=SimpleNamespace(clear_commands=lambda **kwargs:None,add_command=unittest.mock.Mock(),get_command=lambda name: None,sync=AsyncMock())
        fake=SimpleNamespace(tree=tree,_synced_guild_ids=set());guild=SimpleNamespace(id=1,name='Test')
        self.assertTrue(await Bot.sync_guild_commands(fake,guild))
        command=tree.add_command.call_args_list[0].args[0]
        self.assertEqual(command.name,'admin')
        self.assertIs(tree.add_command.call_args_list[0].kwargs['guild'],guild)
        self.assertEqual({x.name for x in command.commands},{'add','remove'})
