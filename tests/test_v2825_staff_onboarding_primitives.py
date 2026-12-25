import unittest
from types import SimpleNamespace
import discord
from core.staff_onboarding import validate_template,notebook_name,choose_staff_role,private_notebook_overwrites,notebook_is_private,private_thread_parent_safe,resource_embed,notebook_welcome_embed,overwrite_fingerprint


class Fake:
    def __init__(self,id,position=0):self.id=id;self.position=position


class StaffOnboardingPrimitives(unittest.TestCase):
    def test_template_preserves_unicode_emoji_and_rejects_expression_injection(self):
        self.assertEqual(notebook_name('{emoji}-{username}-notebook','🛡️','Jane Doe',5,'Moderator'),'🛡️-jane-doe-notebook')
        self.assertEqual(notebook_name('【📗】{username}-notebook','🛡️','Jane Doe',5,'Moderator'),'【📗】jane-doe-notebook')
        for value in ('{username.__class__}','{role!r}','{user_id:04d}','{unknown}','{'):
            with self.assertRaises(ValueError):validate_template(value)

    def test_notebook_welcome_embed_uses_configured_guide_and_private_member_spoiler(self):
        embed=notebook_welcome_embed('Example Server',123,456)
        self.assertEqual(embed.title,'👋 Welcome to Example Server!')
        self.assertIn('<#456>',embed.description)
        self.assertIn('|| <@123> ||',embed.description)
        self.assertIn('📌 Getting Started',embed.description)
        self.assertIn('💬 Need Help?',embed.description)
        fallback=notebook_welcome_embed('Example Server',123)
        self.assertIn('ask a Manager+',fallback.description)
    def test_highest_configured_role_not_unrelated_high_role(self):
        member=SimpleNamespace(roles=[Fake(1,1),Fake(2,5),Fake(3,100)])
        rows=[{'role_id':'1'},{'role_id':'2'}]
        self.assertEqual(choose_staff_role(member,rows)['role_id'],'2')
        self.assertIsNone(choose_staff_role(member,[]))
    def test_private_explicit_roles_and_admin_bypass_documented(self):
        everyone=Fake(1);bot=Fake(2);owner=Fake(3);manager=Fake(4);senior=Fake(5)
        guild=SimpleNamespace(default_role=everyone,me=bot)
        ow=private_notebook_overwrites(guild,owner,[manager],senior)
        self.assertFalse(ow[everyone].view_channel);self.assertTrue(ow[owner].view_channel)
        self.assertTrue(ow[senior].view_channel);self.assertTrue(ow[manager].view_channel)
        with self.assertRaises(ValueError):private_notebook_overwrites(guild,owner,[everyone])
        with self.assertRaises(ValueError):private_notebook_overwrites(guild,owner,[])
    def test_privacy_verification_rejects_non_manager_visibility_and_incomplete_cache(self):
        everyone=Fake(1);bot=Fake(2);owner=Fake(3);manager=Fake(4);outsider=Fake(5)
        for obj in (everyone,bot,owner,manager,outsider):
            obj.permissions=SimpleNamespace(administrator=False);obj.guild_permissions=SimpleNamespace(administrator=False);obj.roles=[]
        manager.roles=[manager]
        guild=SimpleNamespace(default_role=everyone,me=bot,owner_id=999,chunked=True,roles=[everyone,manager],members=[bot,owner,manager,outsider])
        visible={bot.id,owner.id,manager.id}
        channel=SimpleNamespace(overwrites={},permissions_for=lambda obj:SimpleNamespace(view_channel=obj.id in visible,send_messages=True,manage_channels=True))
        self.assertTrue(notebook_is_private(guild,channel,owner,[manager]))
        visible.add(outsider.id);self.assertFalse(notebook_is_private(guild,channel,owner,[manager]))
        visible.remove(outsider.id);guild.chunked=False;self.assertFalse(notebook_is_private(guild,channel,owner,[manager]))

    def test_unknown_notebook_overwrite_cannot_silently_grant_a_departed_account(self):
        everyone=Fake(1);bot=Fake(2);owner=Fake(3);manager=Fake(4)
        for obj in (everyone,bot,owner,manager):
            obj.permissions=SimpleNamespace(administrator=False);obj.guild_permissions=SimpleNamespace(administrator=False);obj.roles=[]
        guild=SimpleNamespace(default_role=everyone,me=bot,owner_id=999,chunked=True,roles=[everyone,manager],members=[bot,owner])
        visible={bot.id,owner.id,manager.id}
        channel=SimpleNamespace(overwrites={},permissions_for=lambda obj:SimpleNamespace(view_channel=obj.id in visible,send_messages=True,manage_channels=True))
        self.assertTrue(notebook_is_private(guild,channel,owner,[manager]))
        unknown=discord.Object(id=76,type=discord.User)
        channel.overwrites[unknown]=discord.PermissionOverwrite(view_channel=True)
        self.assertFalse(notebook_is_private(guild,channel,owner,[manager]))
        channel.overwrites[unknown]=discord.PermissionOverwrite(view_channel=False)
        self.assertTrue(notebook_is_private(guild,channel,owner,[manager]))
        channel.overwrites[discord.Object(id=77,type=discord.Role)]=discord.PermissionOverwrite(view_channel=False)
        self.assertFalse(notebook_is_private(guild,channel,owner,[manager]))

    def test_private_thread_parent_rejects_manage_threads_for_non_managers(self):
        everyone=Fake(1);bot=Fake(2);manager=Fake(4);ordinary=Fake(5);member=Fake(6)
        for obj in (everyone,bot,manager,ordinary,member):
            obj.permissions=SimpleNamespace(administrator=False);obj.guild_permissions=SimpleNamespace(administrator=False);obj.roles=[]
        guild=SimpleNamespace(default_role=everyone,me=bot,owner_id=999,chunked=True,roles=[everyone,manager,ordinary],members=[bot,member])
        powers={manager.id,bot.id}
        parent=SimpleNamespace(overwrites={},permissions_for=lambda obj:SimpleNamespace(view_channel=True,manage_threads=obj.id in powers))
        self.assertTrue(private_thread_parent_safe(guild,parent,[manager]))
        powers.add(ordinary.id);self.assertFalse(private_thread_parent_safe(guild,parent,[manager]))
        powers.remove(ordinary.id);powers.add(member.id);self.assertFalse(private_thread_parent_safe(guild,parent,[manager]))
        member.guild_permissions.administrator=True;self.assertTrue(private_thread_parent_safe(guild,parent,[manager]))
        missing=discord.Object(id=77,type=discord.User)
        parent.overwrites[missing]=discord.PermissionOverwrite(manage_threads=True)
        self.assertFalse(private_thread_parent_safe(guild,parent,[manager]))
        parent.overwrites.clear()
        guild.chunked=False;self.assertFalse(private_thread_parent_safe(guild,parent,[manager]))

    def test_fingerprint_preserves_uncached_role_type(self):
        overwrite=discord.PermissionOverwrite(view_channel=True)
        role=discord.Object(id=77,type=discord.Role);user=discord.Object(id=77,type=discord.User)
        self.assertIn(('role',77),overwrite_fingerprint({role:overwrite}))
        self.assertIn(('member',77),overwrite_fingerprint({user:overwrite}))

    def test_resource_sections_are_bounded(self):
        embed=resource_embed({key:'x'*3000 for key in ('welcome','guide','rules','training','responsibilities','support')})
        self.assertEqual(len(embed.fields),6)
        self.assertTrue(all(len(f.value)<=900 for f in embed.fields))
        self.assertLessEqual(len(embed),6000)
