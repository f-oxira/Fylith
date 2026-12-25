import unittest
from types import SimpleNamespace
import discord
from core.category_refresh import put_field
from core.category_winner_privacy import winner_changes_safe


class Role:
    def __init__(self,id,permissions=0):self.id=id;self.permissions=discord.Permissions(permissions)

class WinnerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.default=Role(1);self.low=Role(2);self.high=Role(3);self.bot=SimpleNamespace(id=9,roles=[])
        self.low_member=SimpleNamespace(id=11,roles=[self.low]);self.host=SimpleNamespace(id=20,roles=[self.low])
        self.g=SimpleNamespace(chunked=True,me=self.bot,owner_id=99,default_role=self.default,
            roles=[self.default,self.low,self.high],members=[self.bot,self.low_member,self.host])
        self.before=put_field({},'r:1','view_channel',False)
        self.before=put_field(self.before,'r:2','view_channel',True)
        self.before=put_field(self.before,'r:2','send_messages',False)
        self.before=put_field(self.before,'m:20','view_channel',True)
        self.before=put_field(self.before,'m:20','send_messages',True)
    def safe(self,after,before=None):return winner_changes_safe(self.g,before or self.before,after,high_role_ids={'3'},privileged_member_ids={'10','20'})
    def test_unchanged_or_unrelated_permissions_are_safe(self):
        self.assertTrue(self.safe(self.before))
        self.assertTrue(self.safe(put_field(self.before,'r:2','attach_files',True)))
    def test_new_low_staff_write_or_manage_access_is_rejected(self):
        for field in ('send_messages','manage_channels','manage_roles','manage_webhooks'):
            self.assertFalse(self.safe(put_field(self.before,'r:2',field,True)),field)
    def test_new_member_specific_write_is_rejected_but_host_exempt(self):
        self.assertFalse(self.safe(put_field(self.before,'m:11','send_messages',True)))
        self.assertTrue(self.safe(put_field(self.before,'m:20','attach_files',True)))
    def test_high_staff_role_is_permitted_and_unknown_member_fails_closed(self):
        after=put_field(put_field(self.before,'r:3','view_channel',True),'r:3','send_messages',True)
        self.assertTrue(self.safe(after))
        self.assertFalse(self.safe(put_field(self.before,'m:90','view_channel',True)))
    def test_low_staff_gains_view_with_inherited_write_rejected(self):
        self.low.permissions=discord.Permissions(send_messages=True)
        before=put_field(self.before,'r:2','view_channel',None)
        before=put_field(before,'r:2','send_messages',None)
        after=put_field(before,'r:2','view_channel',True)
        self.assertFalse(self.safe(after,before=before))
    def test_existing_access_is_not_silently_treated_as_new(self):
        before=put_field(self.before,'m:11','send_messages',True)
        self.assertTrue(self.safe(put_field(before,'r:2','attach_files',True),before=before))
    def test_strict_recovery_requires_no_existing_low_write(self):
        unsafe=put_field(self.before,'m:11','send_messages',True)
        self.assertFalse(winner_changes_safe(self.g,unsafe,unsafe,high_role_ids={'3'},privileged_member_ids={'10','20'},strict=True))
        self.assertTrue(winner_changes_safe(self.g,self.before,self.before,high_role_ids={'3'},privileged_member_ids={'10','20'},strict=True))
    def test_missing_cache_or_roles_fail(self):
        self.g.chunked=False;self.assertFalse(self.safe(self.before));self.g.chunked=True
        self.low_member.roles=[Role(777)];self.assertFalse(self.safe(self.before))
