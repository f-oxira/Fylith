import tempfile, unittest, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from core.database import Database, now_iso
from core.config_store import load_config, save_config
from cogs.staff_directory import build_staff_embed, StaffDirectory, StaffListGroup, INTERVAL

class Role:
    def __init__(self,id,pos,name,hoist): self.id=id;self.position=pos;self.name=name;self.hoist=hoist
class V17Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.roles=[Role(1,1,'staff',True),Role(2,2,'senior',True),Role(3,3,'unhoisted',False),Role(4,4,'owner',True)]
        self.guild=SimpleNamespace(id=1,roles=self.roles,chunked=True,get_role=lambda n:next((r for r in self.roles if r.id==n),None))
        def member(n,ids): return SimpleNamespace(id=n,roles=[r for r in self.roles if r.id in ids],bot=False,mention=f'<@{n}>',display_name=str(n))
        self.guild.members=[member(10,[1,2,3]),member(11,[1,4]),member(10,[1,2,3])]
        cfg=await load_config(self.db,'1');cfg['stafflist']['starting_role_id']='1';await save_config(self.db,'1',cfg);self.cfg=cfg
    async def asyncTearDown(self): await self.db.close();self.tmp.cleanup()
    async def test_role_groups_highest_hoisted_no_duplicates(self):
        e=build_staff_embed(self.guild,self.cfg,'roles'); fields={f.name:f.value for f in e.fields}
        self.assertEqual(list(fields),['owner','senior'])
        self.assertEqual(fields['owner'],'<@11>');self.assertEqual(fields['senior'],'<@10>')
    async def test_refresh_only_edits_changes_and_tracks_post(self):
        e=build_staff_embed(self.guild,self.cfg,'roles');msg=SimpleNamespace(embeds=[e],edit=AsyncMock())
        ch=SimpleNamespace(fetch_message=AsyncMock(return_value=msg));self.guild.get_channel=lambda _:ch
        bot=SimpleNamespace(db=self.db,get_guild=lambda _:self.guild);cog=StaffDirectory(bot)
        await self.db.execute('INSERT INTO staff_list_posts VALUES(?,?,?,?,?)',('1','3','5','roles',0))
        await cog.refresh_due();msg.edit.assert_not_awaited()
        record=await self.db.fetchone('SELECT * FROM staff_list_posts WHERE message_id=?',('5',))
        self.assertGreaterEqual(record['next_check'],int(time.time())+INTERVAL-2)
        self.guild.members=self.guild.members[:1]
        await self.db.execute('UPDATE staff_list_posts SET next_check=0 WHERE message_id=?',('5',))
        await cog.refresh_due();msg.edit.assert_awaited_once()
    async def test_weekly_reset_keeps_alltime_and_other_guild(self):
        for guild,channel in [('1','11'),('2','12')]:
            await self.db.execute('INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,status,closed_by,created_at) VALUES(?,?,?,?,?,?,?)',(guild,channel,'general','4','closed','5',now_iso()))
            await self.db.adjust_staff_activity(guild,'5','6','giveaways',2,'99')
        await self.db.reset_staff_weekly('1')
        a=(await self.db.staff_activity('1','99'))[0];b=(await self.db.staff_activity('2','99'))[0]
        self.assertEqual((a['weekly_tickets'],a['weekly_giveaways'],a['total_tickets'],a['total_giveaways']),(0,0,1,2))
        self.assertEqual((b['weekly_tickets'],b['weekly_giveaways']),(1,2))
    async def test_group(self):
        self.assertEqual({x.name for x in StaffListGroup(None).commands},{'roles','rewards','config'})
