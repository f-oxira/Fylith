import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_iso
from core.config_store import load_config, save_config
from core.checks import manager_plus_roles, is_manager_plus
from cogs.tickets import TicketGroup, can_claim_ticket
from cogs.ticket_categories import TicketCategoriesGroup, report_destination_safe
from cogs.setup_aio import setup_aio
from cogs.configuration import ConfigDashboard
from cogs.giveaways import Giveaways

class Role:
    def __init__(self,id,position): self.id=id; self.position=position; self.name=str(id)

class Member:
    def __init__(self,id,guild,roles):
        self.id=id; self.guild=guild; self.roles=roles; self.mention=f'<@{id}>'; self.guild_permissions=SimpleNamespace(administrator=False)

class V8Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
        self.staff=Role(10,1); self.manager=Role(20,3); self.higher=Role(30,4)
        self.guild=SimpleNamespace(id=1,owner_id=99,roles=[self.staff,self.manager,self.higher],chunked=True)
        self.guild.get_role=lambda n: next((r for r in self.guild.roles if r.id==n),None)
        self.guild.members=[]; self.guild.get_member=lambda n: next((m for m in self.guild.members if m.id==n),None)
        self.cfg=await load_config(self.db,'1'); self.cfg['roles']['staff_team_role_ids']=['10']; self.cfg['roles']['manager_role_ids']=['20']; await save_config(self.db,'1',self.cfg)
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    async def test_higher_manager_roles_can_handle_report(self):
        member=Member(5,self.guild,[self.higher]); self.guild.members=[member]
        self.assertTrue(is_manager_plus(member,self.cfg))
        self.assertTrue(can_claim_ticket(member,self.cfg,{'ticket_type':'staff_report'}))
        self.assertFalse(can_claim_ticket(Member(6,self.guild,[self.staff]),self.cfg,{'ticket_type':'staff_report'}))
        self.assertEqual({r.id for r in manager_plus_roles(self.guild,self.cfg)},{20,30})
    async def test_claim_and_unclaim_restores_overwrites(self):
        claimant=Member(5,self.guild,[self.staff]); other=Member(6,self.guild,[self.staff]); creator=Member(7,self.guild,[])
        self.guild.members=[claimant,other,creator]
        orig=discord.PermissionOverwrite(view_channel=True,send_messages=True)
        channel=SimpleNamespace(id=15,overwrites={self.staff:orig},send=AsyncMock())
        async def edit(**kwargs): channel.overwrites=kwargs['overwrites']
        channel.edit=AsyncMock(side_effect=edit)
        await self.db.execute("INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)",('1','15','general','7','open',now_iso()))
        async def getticket(*args): return await self.db.fetchone('SELECT * FROM tickets WHERE channel_id=?',('15',))
        async def ticket_or_error(inter): return await getticket(),self.guild,channel
        cog=SimpleNamespace(db=self.db,bot=SimpleNamespace(user=SimpleNamespace(id=999)),_close_locks={},_ticket_or_error=ticket_or_error,_get_ticket_from_channel=getticket)
        group=TicketGroup(name='ticket',description='tickets',cog=cog)
        def interaction(who): return SimpleNamespace(guild=self.guild,user=who,response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.tickets.discord.Member',Member):
            await group.get_command('claim').callback(group,interaction(claimant),None)
            row=await getticket(); self.assertEqual(row['staff_id'],'5'); self.assertTrue(row['claim_snapshot'])
            self.assertFalse(channel.overwrites[self.staff].send_messages); self.assertFalse(channel.overwrites[other].send_messages)
            await group.get_command('unclaim').callback(group,interaction(other))
            self.assertEqual((await getticket())['staff_id'],'5')
            await group.get_command('unclaim').callback(group,interaction(claimant))
        self.assertIsNone((await getticket())['staff_id']); self.assertTrue(channel.overwrites[self.staff].send_messages)
        self.assertNotIn(other,channel.overwrites); self.assertNotIn(claimant,channel.overwrites)
    async def test_report_destination_denies_low_staff_but_allows_higher(self):
        self.guild.default_role=Role(1,0)
        category=SimpleNamespace(id=42,permissions_for=lambda role:SimpleNamespace(view_channel=role.id in (10,30)))
        self.assertFalse(report_destination_safe(self.guild,category,self.cfg))
        category.permissions_for=lambda role:SimpleNamespace(view_channel=role.id==30)
        self.assertTrue(report_destination_safe(self.guild,category,self.cfg))
    async def test_aio_requires_manager_and_admin(self):
        user=Member(99,self.guild,[]); self.guild.get_member=lambda _:user
        cog=SimpleNamespace(db=self.db,bot=SimpleNamespace(db=self.db))
        self.cfg['roles']['manager_role_ids']=[]; await save_config(self.db,'1',self.cfg)
        inter=SimpleNamespace(guild=self.guild,user=user,response=SimpleNamespace(send_message=AsyncMock()))
        await setup_aio(cog,inter)
        self.assertIn('First configure',inter.response.send_message.await_args.args[0])
    def test_command_shapes(self):
        bot=SimpleNamespace()
        group=TicketCategoriesGroup(bot)
        self.assertEqual({c.name for c in group.commands},{'category','move','moveany'})
        self.assertEqual({c.name for c in group.get_command('category').commands},{'add','remove','create'})
        self.assertIn('aio',[c.name for c in ConfigDashboard.ConfigGroup(None).commands])
        self.assertFalse(hasattr(Giveaways,'gwcreate'))
    async def test_aio_creates_once_and_reuses(self):
        class Category:
            def __init__(self,id,name,private=True): self.id=id; self.name=name; self.private=private
            def permissions_for(self,role): return SimpleNamespace(view_channel=not self.private)
        class Text:
            def __init__(self,id,name): self.id=id; self.name=name
            def permissions_for(self,role): return SimpleNamespace(view_channel=False)
        all_channels={}; serial=iter(range(100,200)); default=Role(1,0); botmember=Member(999,self.guild,[])
        self.guild.default_role=default; self.guild.me=botmember; self.guild.get_channel=lambda n: all_channels.get(n)
        async def create_category(name, **kw):
            x=Category(next(serial),name,name!='Ticket Panels'); all_channels[x.id]=x; return x
        async def create_text_channel(name, **kw):
            x=Text(next(serial),name);all_channels[x.id]=x;return x
        self.guild.create_category=AsyncMock(side_effect=create_category); self.guild.create_text_channel=AsyncMock(side_effect=create_text_channel)
        actor=Member(99,self.guild,[]); self.guild.members=[actor];
        bot=SimpleNamespace(refresh_panels=AsyncMock()); cog=SimpleNamespace(db=self.db,bot=bot)
        def inter(): return SimpleNamespace(guild=self.guild,user=actor,response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.setup_aio.discord.CategoryChannel',Category), patch('cogs.setup_aio.discord.TextChannel',Text):
            first=inter(); await setup_aio(cog,first)
            self.assertEqual(self.guild.create_category.await_count,5); self.assertEqual(self.guild.create_text_channel.await_count,9)
            self.assertIn('completed',first.followup.send.await_args.args[0])
            await setup_aio(cog,inter())
            self.assertEqual(self.guild.create_category.await_count,5); self.assertEqual(self.guild.create_text_channel.await_count,9)
