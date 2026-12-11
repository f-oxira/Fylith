import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database
from cogs.reaction_roles import ReactionRoles,role_policy,ReactionRoleGroup

class Role:
    def __init__(self,id,perms=0,pos=1):self.id=id;self.permissions=discord.Permissions(perms);self.position=pos;self.managed=False
    def __ge__(self,other):return self.position>=other.position

class ReactionRoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.default=Role(1,pos=0);self.top=Role(99,pos=10);self.role=Role(10)
        self.channel=SimpleNamespace(id=4,overwrites_for=lambda _:discord.PermissionOverwrite())
        self.member=SimpleNamespace(id=7,bot=False,roles=[],add_roles=AsyncMock(),remove_roles=AsyncMock())
        self.guild=SimpleNamespace(id=1,default_role=self.default,me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True),top_role=self.top),channels=[self.channel],get_role=lambda _:self.role,get_member=lambda _:self.member)
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99),get_guild=lambda _:self.guild,log_event=AsyncMock())
        self.cog=ReactionRoles(self.bot)
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_policy_rejects_admin_and_detects_changes(self):
        fingerprint,_=role_policy(self.guild,self.role)
        self.role.permissions=discord.Permissions(send_messages=True)
        new,privileged=role_policy(self.guild,self.role)
        self.assertNotEqual(fingerprint,new);self.assertTrue(privileged)
        self.role.permissions=discord.Permissions(administrator=True)
        with self.assertRaises(ValueError):role_policy(self.guild,self.role)
    async def test_bot_grants_are_tracked_but_preexisting_roles_not_removed(self):
        digest,_=role_policy(self.guild,self.role)
        await self.db.execute('INSERT INTO reaction_roles VALUES(?,?,?,?,?,?,?)',('1','4','8','⭐','⭐','10',digest))
        p=SimpleNamespace(guild_id=1,user_id=7,message_id=8,emoji=SimpleNamespace(id=None,__str__=lambda self:'⭐'),member=self.member)
        # Special methods are resolved on the class, not the instance.
        class Emoji:
            id=None
            def __str__(self):return '⭐'
        p.emoji=Emoji()
        await self.cog.react(p,True);self.member.add_roles.assert_awaited_once()
        self.member.roles=[self.role];await self.cog.react(p,False);self.member.remove_roles.assert_awaited_once()
        self.member.remove_roles.reset_mock();await self.cog.react(p,True);await self.cog.react(p,False)
        self.member.remove_roles.assert_not_awaited()
    async def test_changed_role_is_not_granted(self):
        digest,_=role_policy(self.guild,self.role)
        await self.db.execute('INSERT INTO reaction_roles VALUES(?,?,?,?,?,?,?)',('1','4','8','⭐','⭐','10',digest))
        self.role.permissions=discord.Permissions(send_messages=True)
        class Emoji:
            id=None
            def __str__(self):return '⭐'
        await self.cog.react(SimpleNamespace(guild_id=1,user_id=7,message_id=8,emoji=Emoji(),member=self.member),True)
        self.member.add_roles.assert_not_awaited()
    async def test_privileged_mapping_requires_administrator_confirmation(self):
        self.role.permissions=discord.Permissions(send_messages=True)
        g=ReactionRoleGroup(self.bot)
        user=SimpleNamespace(id=7,guild_permissions=SimpleNamespace(manage_roles=True,administrator=False),top_role=self.top)
        self.guild.owner_id=50
        i=SimpleNamespace(guild=self.guild,user=user,response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.reaction_roles.manager',AsyncMock(return_value=True)):
            await g.get_command('add').callback(g,i,self.channel,'8','⭐',self.role,True)
        self.assertIn('Discord administrator',i.response.send_message.await_args.args[0])
        self.assertEqual(await self.db.fetchall('SELECT * FROM reaction_roles'),[])
    async def test_privilege_change_blocks_grant_but_allows_owned_removal(self):
        digest,_=role_policy(self.guild,self.role)
        await self.db.execute('INSERT INTO reaction_roles VALUES(?,?,?,?,?,?,?)',('1','4','8','⭐','⭐','10',digest))
        await self.db.execute('INSERT INTO reaction_role_grants VALUES(?,?,?)',('1','10','7'))
        self.role.permissions=discord.Permissions(administrator=True)
        class Emoji:
            id=None
            def __str__(self):return '⭐'
        payload=SimpleNamespace(guild_id=1,user_id=7,message_id=8,emoji=Emoji(),member=self.member)
        await self.cog.react(payload,True);self.member.add_roles.assert_not_awaited()
        await self.cog.react(payload,False);self.member.remove_roles.assert_awaited_once()
