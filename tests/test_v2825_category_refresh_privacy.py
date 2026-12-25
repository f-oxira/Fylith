import unittest
from types import SimpleNamespace
import discord
from core.category_refresh_privacy import private_report_map
from core.category_refresh import put_field


class Role:
    def __init__(self,id,permissions=0):self.id=id;self.permissions=discord.Permissions(permissions)

class Member:
    def __init__(self,id,roles=()):self.id=id;self.roles=list(roles)


class ReportPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.everyone=Role(1);self.manager=Role(2);self.staff=Role(3);self.extra=Role(4)
        self.opener=Member(10,[self.staff]);self.bot=Member(9);self.outsider=Member(11,[self.staff]);self.admin=Member(12)
        self.guild=SimpleNamespace(default_role=self.everyone,me=self.bot,owner_id=99,chunked=True,
            roles=[self.everyone,self.manager,self.staff,self.extra],members=[self.opener,self.bot,self.outsider,self.admin])
        self.base=put_field({},'r:1','view_channel',False)
        self.base=put_field(self.base,'r:2','view_channel',True)
        self.base=put_field(self.base,'m:10','view_channel',True)
        self.base=put_field(self.base,'m:9','view_channel',True)
    def safe(self,data):return private_report_map(self.guild,data,creator_id=10,manager_roles=[self.manager])
    def test_private_manager_and_reporter_only(self):self.assertTrue(self.safe(self.base))
    def test_nonmanager_role_and_member_grants_fail(self):
        self.assertFalse(self.safe(put_field(self.base,'r:3','view_channel',True)))
        self.assertFalse(self.safe(put_field(self.base,'m:11','view_channel',True)))
    def test_role_union_member_allow_wins_over_role_deny(self):
        data=put_field(self.base,'r:3','view_channel',False)
        data=put_field(data,'m:11','view_channel',True)
        self.assertFalse(self.safe(data))
    def test_unknown_member_allow_and_missing_role_fail(self):
        self.assertFalse(self.safe(put_field(self.base,'m:88','view_channel',True)))
        self.assertFalse(self.safe(put_field(self.base,'r:88','view_channel',True)))
    def test_managers_and_administrators_are_exempt(self):
        self.outsider.roles=[self.staff,self.manager]
        self.assertTrue(self.safe(put_field(self.base,'m:11','view_channel',True)))
        admin_role=Role(5,discord.Permissions.VALID_FLAGS['administrator']);self.guild.roles.append(admin_role)
        self.admin.roles=[admin_role]
        self.assertTrue(self.safe(self.base))
    def test_member_cache_and_manager_identity_are_required(self):
        self.guild.chunked=False;self.assertFalse(self.safe(self.base));self.guild.chunked=True
        self.assertFalse(private_report_map(self.guild,self.base,creator_id=10,manager_roles=[]))
        self.assertFalse(private_report_map(self.guild,self.base,creator_id=10,manager_roles=[self.everyone]))
    def test_default_server_permissions_and_channel_deny(self):
        self.everyone.permissions=discord.Permissions(view_channel=True)
        self.assertTrue(self.safe(self.base))
        self.assertFalse(self.safe(put_field(self.base,'r:1','view_channel',None)))
    def test_missing_member_role_fails_closed(self):
        self.outsider.roles=[Role(999)]
        self.assertFalse(self.safe(self.base))
