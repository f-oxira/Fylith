import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_iso
from core.config_store import load_config, save_config
from cogs.suggestions import Suggestions, SuggestionGroup
from cogs.giveaways import Giveaways

class FakeText:
    pass
class Obj:
    def __init__(self,id): self.id=id

class V10Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()
    async def test_suggestion_submit_in_public_channel_without_configuration(self):
        default,me=Obj(1),Obj(9); guild=SimpleNamespace(id=1,default_role=default,me=me)
        channel=FakeText();channel.guild=guild;channel.id=11;channel.mention='<#11>'
        channel.permissions_for=lambda role:SimpleNamespace(view_channel=True,send_messages=True,embed_links=True)
        message=SimpleNamespace(id=101);channel.send=AsyncMock(return_value=message)
        review=FakeText();review.guild=guild;review.id=12
        review.permissions_for=lambda role:SimpleNamespace(view_channel=role is me,send_messages=True,embed_links=True,read_message_history=True)
        review.send=AsyncMock(return_value=SimpleNamespace(id=102,delete=AsyncMock()))
        guild.get_channel=lambda _:review;guild.get_role=lambda _:None;guild.roles=[]
        cfg=await load_config(self.db,'1');cfg['channels']['suggestions_review_channel_id']='12';await save_config(self.db,'1',cfg)
        bot=SimpleNamespace(db=self.db);cog=Suggestions(bot);bot.get_cog=lambda _:cog
        inter=SimpleNamespace(guild=guild,channel=channel,user=SimpleNamespace(id=2,bot=False),response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        group=SuggestionGroup(bot)
        with patch('cogs.suggestions.discord.TextChannel',FakeText):
            await group.get_command('submit').callback(group,inter,'A good idea')
        channel.send.assert_awaited_once()
        row=await self.db.fetchone('SELECT * FROM suggestions WHERE message_id=?',('101',))
        self.assertEqual(row['content'],'A good idea'); self.assertEqual(row['channel_id'],'11')
        self.assertIn('posted',inter.followup.send.await_args.args[0])
    async def test_suggestion_missing_bot_permission_says_why(self):
        default,me=Obj(1),Obj(9);guild=SimpleNamespace(id=1,default_role=default,me=me)
        channel=FakeText();channel.guild=guild;channel.permissions_for=lambda role:SimpleNamespace(view_channel=True,send_messages=role is not me,embed_links=True)
        inter=SimpleNamespace(guild=guild,channel=channel,user=SimpleNamespace(id=2,bot=False),response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        group=SuggestionGroup(SimpleNamespace(db=self.db))
        with patch('cogs.suggestions.discord.TextChannel',FakeText): await group.get_command('submit').callback(group,inter,'Idea')
        self.assertIn('Send Messages',inter.followup.send.await_args.args[0])
        self.assertIsNone(await self.db.fetchone('SELECT * FROM suggestions'))
    async def test_winner_category_is_private_and_bot_can_see_ticket(self):
        class Category:
            def __init__(self,id): self.id=id
        guild=SimpleNamespace(id=1,default_role=Obj(1),me=Obj(99),roles=[],channels=[],chunked=True,members=[])
        guild.get_role=lambda _:None;guild.get_member=lambda _:SimpleNamespace(name="winner")
        categories=[];tickets=[]
        async def create_category(name,**kwargs):
            category=Category(50);category.overwrites=kwargs['overwrites'];category.permissions_for=lambda _:SimpleNamespace(view_channel=False);categories.append((name,kwargs,category));return category
        channel=SimpleNamespace(id=70,category_id=50,name='winner',mention='<#70>',send=AsyncMock(return_value=SimpleNamespace(id=80)))
        async def create_channel(**kwargs): tickets.append(kwargs);return channel
        guild.create_category=AsyncMock(side_effect=create_category);guild.create_text_channel=AsyncMock(side_effect=create_channel);guild.get_channel=lambda _:None
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,host_name,duration,winner_count,created_at) VALUES(?,?,?,?,?,?,?)",('1','Prize','5','Host',60,1,now_iso()))
        gw=dict(await self.db.get_giveaway_by_id(gid))
        bot=SimpleNamespace(db=self.db,storage=SimpleNamespace(sync_database=AsyncMock()),log_event=AsyncMock())
        cog=Giveaways(bot);cfg=await load_config(self.db,'1')
        with patch('cogs.giveaways.discord.CategoryChannel',Category), patch('cogs.giveaways.unique_channel_name',AsyncMock(return_value='winner')):
            result=await cog.create_winner_ticket(guild,gw,'7',cfg)
        self.assertEqual(result,'70'); self.assertFalse(categories[0][1]['overwrites'][guild.default_role].view_channel)
        self.assertTrue(tickets[0]['overwrites'][guild.me].send_messages)
        self.assertEqual((await load_config(self.db,'1'))['channels']['winner_ticket_category_id'],'50')
    async def test_winner_conflicting_category_refused_and_job_retryable(self):
        class Category:
            def __init__(self,id):self.id=id
        category=Category(40); guild=SimpleNamespace(id=1,get_channel=lambda _:category)
        cfg=await load_config(self.db,'1');cfg['channels']['winner_ticket_category_id']='40';cfg['channels']['general_ticket_category_id']='40';await save_config(self.db,'1',cfg)
        gid=await self.db.execute("INSERT INTO giveaways(guild_id,prize,host_id,duration,winner_count,created_at) VALUES(?,?,?,?,?,?)",('1','Prize','5',60,1,now_iso()))
        cog=Giveaways(SimpleNamespace(db=self.db)); gw=dict(await self.db.get_giveaway_by_id(gid))
        with patch('cogs.giveaways.discord.CategoryChannel',Category): self.assertIsNone(await cog.create_winner_ticket(guild,gw,'7',cfg))
        self.assertIsNone(await self.db.fetchone('SELECT * FROM winner_ticket_jobs WHERE giveaway_id=?',(gid,)))
