import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_iso
from core.config_store import load_config, save_config
from core.logging import LogService
from cogs.giveaways import Giveaways
from cogs.tickets import OpenTicketView

class Obj:
    def __init__(self,id,position=0):self.id=id;self.position=position

class V12Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_per_person_action_snapshots_and_reset(self):
        tid=await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)',('1','10','general','5','open',now_iso()))
        first=await self.db.ticket_action_stats('1',tid,'created');self.assertEqual((first['weekly'],first['total']),(1,1))
        await self.db.execute("UPDATE tickets SET status='closed',closed_by='5',closed_at=? WHERE id=?",(now_iso(),tid))
        second=await self.db.ticket_action_stats('1',tid,'closed');self.assertEqual((second['weekly'],second['total']),(2,2))
        await self.db.reset_staff_weekly('1')
        tid2=await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)',('1','11','general','5','open',now_iso()))
        third=await self.db.ticket_action_stats('1',tid2,'created');self.assertEqual((third['weekly'],third['total']),(1,3))
        self.assertEqual((await self.db.ticket_action_stats('1',tid,'created'))['weekly'],1)
        await self.db.close();await self.db.init();self.assertEqual((await self.db.ticket_action_stats('1',tid2,'created'))['total'],3)
    async def test_log_channels_and_immutable_embeds(self):
        cfg=await load_config(self.db,'1');cfg['channels']['ticket_created_log_channel_id']='20';cfg['channels']['ticket_log_channel_id']='21';await save_config(self.db,'1',cfg)
        permissions=lambda _:SimpleNamespace(send_messages=True)
        create=SimpleNamespace(send=AsyncMock(),permissions_for=permissions);close=SimpleNamespace(send=AsyncMock(),permissions_for=permissions)
        guild=SimpleNamespace(id=1,name='Test',me=Obj(99),get_channel=lambda n:{20:create,21:close}.get(n))
        log=LogService(SimpleNamespace(db=self.db))
        tid=await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)',('1','10','general','5','open',now_iso()))
        await log.log_event(guild,'ticket_created','created',actor_id='5',activity_kind='ticket',ticket_id=tid)
        embed=create.send.await_args.kwargs['embed'];self.assertEqual(next(f.value for f in embed.fields if f.name=='Ticket actions this week'),'1')
        await self.db.execute("UPDATE tickets SET status='closed',closed_by='5' WHERE id=?",(tid,))
        await log.log_event(guild,'ticket_closed','closed',actor_id='5',activity_kind='ticket',ticket_id=tid)
        self.assertEqual(next(f.value for f in close.send.await_args.kwargs['embed'].fields if f.name=='Ticket actions this week'),'2')
        self.assertEqual(next(f.value for f in embed.fields if f.name=='Ticket actions this week'),'1')
        create.send.assert_awaited_once();close.send.assert_awaited_once()
    async def test_auto_claim_winner_and_permissions(self):
        class Category:
            def __init__(self,id):self.id=id
        normal=Obj(10,1);high=Obj(20,2);intermediate=Obj(30,3);everyone=Obj(1);botmember=Obj(99)
        staff=SimpleNamespace(id=6,roles=[normal]); high_member=SimpleNamespace(id=7,roles=[high])
        # Discord role/member objects are hashable; use simple hashable fakes.
        class Member:
            def __init__(self,id,roles):self.id=id;self.roles=roles;self.mention=f'<@{id}>'
        staff,high_member=Member(6,[normal]),Member(7,[high]);higher_member=Member(11,[normal,intermediate]);category=Category(40)
        category.overwrites={everyone:discord.PermissionOverwrite(view_channel=False),normal:discord.PermissionOverwrite(view_channel=True,send_messages=True),high:discord.PermissionOverwrite(view_channel=True,send_messages=True),intermediate:discord.PermissionOverwrite(view_channel=True,send_messages=True)}
        category.permissions_for=lambda target:SimpleNamespace(view_channel=target is not everyone)
        guild=SimpleNamespace(id=1,default_role=everyone,me=botmember,roles=[normal,high,intermediate],channels=[],chunked=True,members=[staff,high_member,higher_member])
        guild.get_role=lambda n:{10:normal,20:high,30:intermediate}.get(n);guild.get_member=lambda _:SimpleNamespace(name="winner");guild.get_channel=lambda _:category
        channel=SimpleNamespace(id=70,category_id=40,name='winner',mention='<#70>',send=AsyncMock(return_value=SimpleNamespace(id=80)))
        guild.create_text_channel=AsyncMock(return_value=channel)
        cfg=await load_config(self.db,'1');cfg['roles']['staff_team_role_ids']=['10'];cfg['roles']['high_staff_role_ids']=['20'];cfg['channels']['winner_ticket_category_id']='40';await save_config(self.db,'1',cfg)
        gid=await self.db.execute('INSERT INTO giveaways(guild_id,prize,host_id,host_name,duration,winner_count,created_at) VALUES(?,?,?,?,?,?,?)',('1','Prize','5','Host',60,1,now_iso()))
        bot=SimpleNamespace(db=self.db,storage=SimpleNamespace(sync_database=AsyncMock()),log_event=AsyncMock());cog=Giveaways(bot)
        with patch('cogs.giveaways.discord.CategoryChannel',Category),patch('discord.Role',Obj),patch('cogs.giveaways.unique_channel_name',AsyncMock(return_value='winner')):
            self.assertEqual(await cog.create_winner_ticket(guild,dict(await self.db.get_giveaway_by_id(gid)),'8',cfg),'70')
        allowed = channel.send.await_args.kwargs['allowed_mentions']
        self.assertFalse(allowed.roles)
        self.assertEqual({x.id for x in allowed.users},{5,8})
        ow=guild.create_text_channel.await_args.kwargs['overwrites']
        self.assertFalse(ow[normal].send_messages);self.assertFalse(ow[staff].send_messages);self.assertTrue(ow[high].send_messages)
        self.assertTrue(ow[intermediate].send_messages);self.assertNotIn(higher_member,ow)
        self.assertTrue(ow[discord.Object(id=5)].send_messages);self.assertTrue(ow[discord.Object(id=8)].send_messages)
        row=await self.db.fetchone('SELECT * FROM tickets WHERE channel_id=?',('70',));self.assertEqual(row['staff_id'],'5');self.assertIsNotNone(row['claim_snapshot'])
    async def test_unclaim_button_removed(self):
        view=OpenTicketView(SimpleNamespace());self.assertNotIn('ticket:unclaim',[c.custom_id for c in view.children])
    async def test_different_people_have_separate_counts(self):
        tid=await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)',('1','10','general','5','open',now_iso()))
        await self.db.execute("UPDATE tickets SET status='closed',closed_by='6' WHERE id=?",(tid,))
        created=await self.db.ticket_action_stats('1',tid,'created');closed=await self.db.ticket_action_stats('1',tid,'closed')
        self.assertEqual((created['actor_id'],created['total']),('5',1));self.assertEqual((closed['actor_id'],closed['total']),('6',1))
    async def test_legacy_unclaim_controls_are_updated(self):
        from cogs.tickets import Tickets
        await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,created_at) VALUES(?,?,?,?,?,?)',('1','10','general','5','open',now_iso()))
        old=SimpleNamespace(author=SimpleNamespace(id=99),components=[SimpleNamespace(children=[SimpleNamespace(custom_id=x) for x in ('ticket:claim','ticket:unclaim','ticket:close','ticket:request-close')])],edit=AsyncMock())
        async def history(**kwargs): yield old
        channel=SimpleNamespace(history=history);guild=SimpleNamespace(get_channel=lambda _:channel)
        bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=99),wait_until_ready=AsyncMock(),get_guild=lambda _:guild)
        cog=Tickets(bot);await cog._remove_old_unclaim_buttons()
        view=old.edit.await_args.kwargs['view'];self.assertNotIn('ticket:unclaim',[item.custom_id for item in view.children])
