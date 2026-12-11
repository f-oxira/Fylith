import os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database
from cogs.ticket_ping import TicketPing, safe_role, category_ping_roles
from cogs.operator_admin import adjust
from cogs.tickets import TicketGroup
class Role:
    def __init__(self,id,rank=1,perms=0): self.id=id;self.rank=rank;self.permissions=SimpleNamespace(value=perms);self.managed=False;self.mention=f'<@&{id}>'
    def __ge__(self,other): return self.rank>=other.rank
class V25Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.role=Role(3);self.default=Role(1,0);self.guild=SimpleNamespace(id=10,default_role=self.default,me=SimpleNamespace(top_role=Role(9,9),guild_permissions=SimpleNamespace(manage_roles=True)),channels=[],get_role=lambda x:self.role if x==3 else None)
        self.bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99));self.cog=TicketPing(self.bot)
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_category_selection_isolated_and_unregister(self):
        await self.db.execute('INSERT INTO ping_roles VALUES(?,?,?)',('10','3','1️⃣'))
        await self.cog.set_role(self.guild,SimpleNamespace(id=50),self.role,True)
        self.assertEqual([r.id for r in await category_ping_roles(self.db,self.guild,50)],[3])
        self.assertEqual(await category_ping_roles(self.db,self.guild,51),[])
        self.assertEqual(await self.cog.remove_role(self.guild,3),1)
        self.assertEqual(await category_ping_roles(self.db,self.guild,50),[])
    async def test_unsafe_permissions_and_channel_overwrites_denied(self):
        self.assertTrue(safe_role(self.guild,self.role));self.role.permissions.value=8;self.assertFalse(safe_role(self.guild,self.role));self.role.permissions.value=0
        self.guild.channels=[SimpleNamespace(overwrites_for=lambda r:discord.PermissionOverwrite(view_channel=True))]
        self.assertFalse(safe_role(self.guild,self.role))
    async def test_su_admin_guild_default_and_mentions(self):
        target=SimpleNamespace(id=5,bot=False);g=SimpleNamespace(id=10,get_member=lambda n:target if n==5 else None)
        bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99),get_guild=lambda n:g if n==10 else None,storage=SimpleNamespace(sync_database=AsyncMock()))
        m=SimpleNamespace(author=SimpleNamespace(id=42,send=AsyncMock()),guild=g,channel=SimpleNamespace(send=AsyncMock()))
        with patch.dict(os.environ,{'BOT_OPERATOR_IDS':'42'}),patch('cogs.operator_admin.record_admin',AsyncMock(return_value=True)):
            await adjust(bot,m,['admin','add','tickets','<@!5>','2'])
        self.assertEqual((await self.db.staff_activity('10','99'))[0]['total_tickets'],2)
    async def test_command_registration(self):
        group=TicketGroup(name='ticket',description='tickets',cog=SimpleNamespace())
        self.assertEqual({x.name for x in group.get_command('ping').commands},{'create','remove','list','set','send'})
    async def test_reaction_assign_remove(self):
        await self.db.execute('INSERT INTO ping_roles VALUES(?,?,?)',('10','3','1️⃣'))
        await self.db.execute('INSERT INTO ping_panels VALUES(?,?,?)',('10','2','5'))
        member=SimpleNamespace(id=7,bot=False,roles=[],add_roles=AsyncMock(),remove_roles=AsyncMock())
        async def people(): yield SimpleNamespace(id=7)
        reaction=SimpleNamespace(emoji='1️⃣',users=lambda **kw:people())
        msg=SimpleNamespace(reactions=[reaction]);channel=SimpleNamespace(fetch_message=AsyncMock(return_value=msg))
        self.guild.get_channel=lambda _:channel;self.guild.get_member=lambda _:member
        self.bot.get_guild=lambda _:self.guild
        payload=SimpleNamespace(guild_id=10,user_id=7,message_id=5,channel_id=2,emoji='1️⃣')
        await self.cog.react(payload,True);member.add_roles.assert_awaited_once()
        member.roles=[self.role];msg.reactions=[]
        await self.cog.react(payload,False);member.remove_roles.assert_awaited_once()
