import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_iso
from core.config_store import load_config, save_config
from cogs.suggestions import Suggestions, SuggestionReviewView
from cogs.setup_aio import setup_aio

class Role:
    def __init__(self,id,position=0): self.id=id;self.position=position
class V11Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
    async def asyncTearDown(self):
        await self.db.close();self.tmp.cleanup()
    async def test_review_updates_both_posts_and_dms_once(self):
        sid=await self.db.execute('INSERT INTO suggestions(guild_id,author_id,content,status,message_id,channel_id,review_message_id,review_channel_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)',('1','2','My idea','pending','10','11','20','21',now_iso()))
        public=SimpleNamespace(edit=AsyncMock()); review=SimpleNamespace(edit=AsyncMock()); user=SimpleNamespace(send=AsyncMock())
        channels={11:SimpleNamespace(fetch_message=AsyncMock(return_value=public)),21:SimpleNamespace(fetch_message=AsyncMock(return_value=review))}
        bot=SimpleNamespace(db=self.db,get_channel=lambda n:channels[n],get_user=lambda _:user)
        cog=Suggestions(bot);guild=SimpleNamespace(id=1,name='Test'); reviewer=SimpleNamespace(id=3)
        results=await asyncio.gather(cog.review(guild,sid,reviewer,'denied','Not suitable'),cog.review(guild,sid,reviewer,'denied','Not suitable'))
        public.edit.assert_awaited_once();review.edit.assert_awaited_once();user.send.assert_awaited_once()
        row=await self.db.fetchone('SELECT * FROM suggestions WHERE id=?',(sid,))
        self.assertEqual((row['status'],row['review_note']),('denied','Not suitable'))
        self.assertIn('Not suitable',user.send.await_args.kwargs['embed'].description)
        self.assertIsNone(review.edit.await_args.kwargs['view'])
        self.assertTrue(any('already closed' in x for x in results))
    async def test_buttons_persistent_and_manager_check(self):
        bot=SimpleNamespace(db=self.db);view=SuggestionReviewView(bot)
        self.assertEqual({c.custom_id for c in view.children},{'suggestion:accept','suggestion:deny','suggestion:close'})
        class Member: pass
        user=Member();user.id=8;user.roles=[];guild=SimpleNamespace(id=1,owner_id=99,roles=[],get_role=lambda _:None,get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        user.guild=guild;inter=SimpleNamespace(guild=guild,user=user,message=SimpleNamespace(id=20),response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock()))
        with patch('cogs.suggestions.discord.Member',Member): await view.start_review(inter,'denied')
        self.assertIn('Manager+',inter.response.send_message.await_args.args[0]);inter.response.send_modal.assert_not_awaited()
    async def test_aio_repairs_shared_winner_category(self):
        class Category:
            def __init__(self,id,name):self.id=id;self.name=name
            def permissions_for(self,role):return SimpleNamespace(view_channel=False)
        class Text:
            def __init__(self,id,name):self.id=id;self.name=name
            def permissions_for(self,role):return SimpleNamespace(view_channel=False)
        manager=Role(3,2);everyone=Role(1);botmember=Role(99); categories={40:Category(40,'Existing support')}; n=iter(range(100,200))
        guild=SimpleNamespace(id=1,owner_id=50,default_role=everyone,me=botmember,roles=[manager],get_role=lambda i:manager if i==3 else None,get_channel=lambda i:categories.get(i))
        guild.get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False))
        async def makecat(name,**kw):
            cat=Category(next(n),name);categories[cat.id]=cat;return cat
        async def maketext(name,**kw):
            ch=Text(next(n),name);categories[ch.id]=ch;return ch
        guild.create_category=AsyncMock(side_effect=makecat);guild.create_text_channel=AsyncMock(side_effect=maketext)
        cfg=await load_config(self.db,'1');cfg['roles']['manager_role_ids']=['3'];cfg['channels']['general_ticket_category_id']='40';cfg['channels']['winner_ticket_category_id']='40';await save_config(self.db,'1',cfg)
        inter=SimpleNamespace(guild=guild,user=SimpleNamespace(id=50),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        cog=SimpleNamespace(db=self.db,bot=SimpleNamespace(refresh_panels=AsyncMock()))
        with patch('cogs.setup_aio.discord.CategoryChannel',Category),patch('cogs.setup_aio.discord.TextChannel',Text): await setup_aio(cog,inter)
        saved=await load_config(self.db,'1')
        self.assertEqual(saved['channels']['general_ticket_category_id'],'40')
        self.assertNotEqual(saved['channels']['winner_ticket_category_id'],'40')
        self.assertIsNotNone(saved['channels']['suggestions_review_channel_id'])
        self.assertIn('completed',inter.followup.send.await_args.args[0])
