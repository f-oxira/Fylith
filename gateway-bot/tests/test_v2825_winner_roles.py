import unittest
from types import SimpleNamespace as NS
from core.checks import winner_high_roles


class WinnerRolePolicyTests(unittest.TestCase):
    def test_explicit_lower_staff_is_not_promoted_by_role_position(self):
        everyone=NS(id=1,position=0);high=NS(id=2,position=5);lower=NS(id=3,position=10);manager=NS(id=4,position=12);other=NS(id=5,position=7)
        roles=[everyone,high,lower,manager,other]
        guild=NS(default_role=everyone,roles=roles,get_role=lambda id:next((r for r in roles if r.id==id),None))
        cfg={'roles':{'high_staff_role_ids':['2'],'staff_team_role_ids':['3'],'manager_role_ids':['4']}}
        self.assertEqual({r.id for r in winner_high_roles(guild,cfg)},{2,4,5})
    def test_explicit_high_or_manager_takes_precedence_over_lower(self):
        everyone=NS(id=1,position=0);high=NS(id=2,position=5)
        roles=[everyone,high];guild=NS(default_role=everyone,roles=roles,get_role=lambda id:next((r for r in roles if r.id==id),None))
        cfg={'roles':{'high_staff_role_ids':['2'],'staff_team_role_ids':['2'],'manager_role_ids':[]}}
        self.assertEqual([r.id for r in winner_high_roles(guild,cfg)],[2])
