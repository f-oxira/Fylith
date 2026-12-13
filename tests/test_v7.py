import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from core.database import Database, now_epoch, now_iso
from cogs.giveaways import parse_duration, GiveawayEntryView, Giveaways, GiveawayGroup
from cogs.staff import StaffGroup
from bot import Bot

class V7Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db.sqlite')); await self.db.init()
    async def asyncTearDown(self):
        await self.db.close(); self.tmp.cleanup()
    def test_duration_and_slash_option(self):
        self.assertEqual(parse_duration('6m'),360); self.assertEqual(parse_duration('6'),360)
        self.assertEqual(parse_duration('2h'),7200); self.assertEqual(parse_duration('1d'),86400)
        self.assertEqual(parse_duration('60s'),60)
        for value in ('', '-2m','1x','0m','30s','9999999999d'):
            with self.assertRaises(ValueError): parse_duration(value)
        param=next(p for p in GiveawayGroup(name='gw',description='gw').get_command('create').parameters if p.name=='duration')
        self.assertEqual(param.type,discord.AppCommandOptionType.string)
    async def test_entry_count_updates_and_ended_no_edit(self):
        gid=await self.db.execute("INSERT INTO giveaways (guild_id,prize,host_id,message_id,channel_id,duration,winner_count,ends_at_epoch,created_at) VALUES (?,?,?,?,?,?,?,?,?)",('1','x','9','11','10',60,1,now_epoch()+100,now_iso()))
        bot=SimpleNamespace(db=self.db,user=SimpleNamespace(id=9))
        cog=Giveaways(bot); bot.get_cog=lambda _:cog
        embed=discord.Embed(title='Giveaway');embed.add_field(name='Entries',value='0')
        message=SimpleNamespace(id=11,embeds=[embed],edit=AsyncMock())
        inter=SimpleNamespace(guild=SimpleNamespace(id=1),message=message,user=SimpleNamespace(id=2),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        view=GiveawayEntryView(bot); await view.change_entry(inter,True)
        self.assertEqual(message.edit.await_args.kwargs['embed'].fields[0].value,'1')
        inter.response.send_message.reset_mock(); message.edit.reset_mock()
        await view.change_entry(inter,False)
        self.assertEqual(message.edit.await_args.kwargs['embed'].fields[0].value,'0')
        await self.db.execute("UPDATE giveaways SET status='completed' WHERE id=?",(gid,))
        message.edit.reset_mock(); await cog.refresh_entry_count(gid,message); message.edit.assert_not_awaited()
    async def test_leaderboard_public_but_restricted(self):
        group=StaffGroup(SimpleNamespace(db=self.db,user=SimpleNamespace(id=999)))
        guild=SimpleNamespace(id=1,chunked=True,owner_id=100,get_member=lambda _:SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)))
        user=SimpleNamespace(id=2,roles=[SimpleNamespace(id=3)],guild=guild)
        inter=SimpleNamespace(guild=guild,user=user,response=SimpleNamespace(defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
        cfg={'roles':{'manager_role_ids':['3'],'high_staff_role_ids':['2'],'staff_team_role_ids':['1']}}
        with patch('cogs.staff.discord.Member',SimpleNamespace), patch('cogs.staff.load_config',AsyncMock(return_value=cfg)):
            await group.get_command('lb').show(inter,'weekly')
        self.assertFalse(inter.response.defer.await_args.kwargs.get('ephemeral',False))
        self.assertFalse(inter.followup.send.await_args.kwargs.get('ephemeral',False))
    async def test_sync_clears_guild_duplicates(self):
        tree=SimpleNamespace(add_command=lambda *a, **kw: None,clear_commands=lambda **kw: calls.append(kw),sync=AsyncMock(),get_command=lambda name: None,copy_global_to=lambda **kw: self.fail('must not copy guild commands'))
        calls=[]; guild=SimpleNamespace(id=123,name='Test'); fake=SimpleNamespace(tree=tree,_synced_guild_ids=set())
        await Bot.sync_guild_commands(fake,guild)
        self.assertEqual(calls,[{'guild':guild}]); tree.sync.assert_awaited_once_with(guild=guild)
