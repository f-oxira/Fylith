import unittest
import discord
from core.category_refresh import merge,parse,dump,keep_targets,plan,plan_claimed_ticket,get_field,put_field


class CategoryMergeTests(unittest.TestCase):
    def test_changed_parent_bits_propagate_when_unmodified(self):
        old={'r:1':[0,1],'r:2':[2,0]};new={'r:1':[0,1],'r:2':[4,0],'r:3':[8,0]}
        self.assertEqual(merge(old,old,new),new)
    def test_manual_and_claim_changes_win_per_permission_bit(self):
        old={'r:2':[3,0]};current={'r:2':[1,2]};new={'r:2':[7,0]}
        self.assertEqual(merge(old,current,new),{'r:2':[5,2]})
    def test_removing_parent_does_not_remove_user_specific_overrides(self):
        self.assertEqual(merge({'r:2':[1,0]},{'r:2':[3,0],'m:3':[4,0]},{}),{'r:2':[2,0],'m:3':[4,0]})
    def test_removed_permission_intentionally_stays_removed(self):
        self.assertEqual(merge({'r:2':[1,0]},{}, {'r:2':[1,2]}),{'r:2':[0,2]})
    def test_target_pin_preserves_full_opener_or_bot_override(self):
        self.assertEqual(keep_targets({'m:3':[3,0]},{'m:3':[4,0]},['m:3']),{'m:3':[4,0]})
        self.assertEqual(keep_targets({'m:3':[3,0]},{},['m:3']),{})
    def test_claim_snapshot_tracks_category_changes_without_enabling_write(self):
        old={'r:2':[0,0]};new=put_field(put_field({},'r:2','view_channel',True),'r:2','send_messages',True)
        result,snap=plan(old,{},new,claim_snapshot={},restrict_changed={'r:2'})
        self.assertFalse(get_field(result,'r:2','send_messages'))
        self.assertTrue(snap['2']['send_messages']);self.assertTrue(snap['2']['view_channel'])
    def test_existing_claim_snapshot_inherits_new_parent_after_unclaim(self):
        old=put_field({},'r:2','send_messages',True);new=put_field({},'r:2','send_messages',None)
        current=put_field({},'r:2','send_messages',False)
        claim={'2':{'view_channel':None,'send_messages':True,'read_message_history':None,'changed_history':False}}
        result,snap=plan(old,current,new,claim_snapshot=claim,restrict_changed={'r:2'})
        self.assertFalse(get_field(result,'r:2','send_messages'));self.assertIsNone(snap['2']['send_messages'])
    def test_claim_planner_keeps_readonly_and_updates_post_unclaim_snapshot(self):
        old=put_field({},'r:2','send_messages',False)
        updated=put_field(old,'r:2','send_messages',True)
        current=put_field(old,'m:3','send_messages',False)
        claim={'2':{'view_channel':None,'send_messages':False,'read_message_history':None,'changed_history':False},
               '3':{'view_channel':None,'send_messages':None,'read_message_history':None,'changed_history':False}}
        result,after=plan_claimed_ticket(old,current,updated,protected=(),claim_snapshot=claim,restricted={'r:2','m:3'})
        self.assertFalse(get_field(result,'r:2','send_messages'));self.assertFalse(get_field(result,'m:3','send_messages'))
        self.assertTrue(after['2']['send_messages']);self.assertIsNone(after['3']['send_messages'])
        self.assertFalse(claim['2']['send_messages'])
    def test_claim_planner_fails_on_new_staff_or_manual_permission_change(self):
        old={};updated=put_field({},'r:2','send_messages',True)
        entry={'view_channel':None,'send_messages':None,'read_message_history':None,'changed_history':False}
        current=put_field({},'r:2','send_messages',False)
        with self.assertRaises(ValueError):plan_claimed_ticket(old,current,updated,protected=(),claim_snapshot={},restricted={'r:2'})
        with self.assertRaises(ValueError):plan_claimed_ticket(old,{},updated,protected=(),claim_snapshot={'2':entry},restricted={'r:2'})
    def test_claim_snapshot_rejects_malformed_entries_and_ambiguous_targets(self):
        entry={'view_channel':None,'send_messages':True,'read_message_history':None,'changed_history':False}
        for invalid in ({'2':{'send_messages':True}}, {'2':{**entry,'send_messages':1}}, {'2':{**entry,'changed_history':None}}, {'bad':entry}, {'2':[]}):
            with self.assertRaises(ValueError):plan({}, {}, {}, claim_snapshot=invalid)
        with self.assertRaises(ValueError):plan({'r:2':[1,0]}, {'m:2':[1,0]}, {}, claim_snapshot={'2':entry})
    def test_invalid_snapshot_fails_closed(self):
        for obj in ({'x:1':[0,0]},{'r:abc':[0,0]},{'r:1':[1,1]},{'r:1':[True,0]},{'r:1':[-1,0]}):
            with self.assertRaises(ValueError):parse(obj)
    def test_deterministic_encoding(self):
        self.assertEqual(dump({'r:2':[2,0],'m:1':[0,1]}),'{"m:1":[0,1],"r:2":[2,0]}')
