import unittest
from types import SimpleNamespace
from core.category_claim_policy import claim_targets
from core.category_refresh import plan_claimed_ticket,put_field,get_field


class ClaimPolicyTests(unittest.TestCase):
    def setUp(self):
        self.default=SimpleNamespace(id=1);self.staff=SimpleNamespace(id=2);self.other=SimpleNamespace(id=3)
        self.open=SimpleNamespace(id=10,roles=[self.staff]);self.claimant=SimpleNamespace(id=11,roles=[self.staff])
        self.bot=SimpleNamespace(id=9,roles=[]);self.staff_member=SimpleNamespace(id=12,roles=[self.staff])
        self.guild=SimpleNamespace(chunked=True,default_role=self.default,roles=[self.default,self.staff,self.other],members=[self.open,self.claimant,self.bot,self.staff_member])
    def targets(self):return claim_targets(self.guild,creator_id='10',claimant_id='11',bot_id='9',staff_role_ids=['2'])
    def test_inventory_protects_principals_and_restricts_roles_and_members(self):
        protected,restricted=self.targets()
        self.assertEqual(protected,{'r:1','m:10','m:11','m:9'})
        self.assertEqual(restricted,{'r:2','m:12'})
    def test_rejects_incomplete_cache_everyone_and_missing_roles(self):
        self.guild.chunked=False
        with self.assertRaises(ValueError):self.targets()
        self.guild.chunked=True
        for ids in ([],['1'],['999'],['bad']):
            with self.assertRaises(ValueError):claim_targets(self.guild,creator_id='10',claimant_id='11',bot_id='9',staff_role_ids=ids)
        self.staff_member.roles=[SimpleNamespace(id=999)]
        with self.assertRaises(ValueError):self.targets()
    def test_new_staff_after_claim_is_not_silently_granted_or_denied(self):
        protected,restricted=self.targets()
        old=put_field({},'r:2','send_messages',True)
        current=put_field(put_field({},'r:2','send_messages',False),'m:12','send_messages',False)
        snapshot={'2':{'view_channel':None,'send_messages':True,'read_message_history':None,'changed_history':False}}
        with self.assertRaises(ValueError):
            plan_claimed_ticket(old,current,old,protected=protected,restricted=restricted,claim_snapshot=snapshot)
        snapshot['12']={'view_channel':None,'send_messages':None,'read_message_history':None,'changed_history':False}
        result,_=plan_claimed_ticket(old,current,old,protected=protected,restricted=restricted,claim_snapshot=snapshot)
        self.assertFalse(get_field(result,'m:12','send_messages'))
