import tempfile, unittest, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from core.database import Database, now_iso
from core.config_store import load_config, save_config
from cogs.staff_directory import build_staff_embed, StaffDirectory, StaffListGroup, INTERVAL

class Role:
    def __init__(self,id,pos,name,hoist): self.id=id;self.position=pos;self.name=name;self.hoist=hoist;self.mention=f'<@&{id}>'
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
        self.assertEqual({x.name for x in StaffListGroup(None).commands},{'roles','rewards','preview','status','config'})

    async def test_status_reports_member_intent_roles_permissions_and_refresh_tracking(self):
        from unittest.mock import Mock, patch
        class Manager:
            pass
        bot=SimpleNamespace(db=self.db,intents=SimpleNamespace(members=True))
        bot_member=SimpleNamespace()
        self.guild.me=bot_member
        self.guild.member_count=3
        channel=SimpleNamespace(permissions_for=Mock(return_value=SimpleNamespace(send_messages=True,embed_links=False)))
        interaction=SimpleNamespace(guild=self.guild,user=Manager(),channel=channel,response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.staff_directory.discord.Member',Manager),patch.dict(StaffDirectory.status.__globals__,{'tier':lambda *_args:'manager'}):
            await StaffDirectory(bot).status(interaction)
        interaction.response.send_message.assert_awaited_once()
        result=interaction.response.send_message.await_args.kwargs
        self.assertTrue(result['ephemeral'])
        description=result['embed'].description
        self.assertIn('Starting role:',description)
        self.assertIn('Server Members intent requested by this bot: yes',description)
        self.assertIn('Send Messages yes; Embed Links no',description)
        self.assertIn('Display role members separately',description)

    async def test_post_chunk_failure_returns_actionable_private_error(self):
        from unittest.mock import patch
        import discord
        class Manager:
            pass
        self.guild.chunked=False
        self.guild.chunk=AsyncMock(side_effect=discord.ClientException('missing privileged intent'))
        channel=SimpleNamespace(id=3,send=AsyncMock())
        interaction=SimpleNamespace(
            guild=self.guild,user=Manager(),channel=channel,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.staff_directory.discord.Member',Manager),patch.dict(StaffDirectory.post.__globals__,{'tier':lambda *_args:'manager'}):
            await StaffDirectory(SimpleNamespace(db=self.db)).post(interaction,'roles')
        self.assertTrue(interaction.response.defer.await_args.kwargs['thinking'])
        self.assertTrue(interaction.followup.send.await_args.kwargs['ephemeral'])
        self.assertIn('Server Members intent',interaction.followup.send.await_args.args[0])
        channel.send.assert_not_awaited()

    async def test_preview_is_ephemeral_and_never_posts_or_tracks_a_message(self):
        from unittest.mock import patch
        import discord
        class Manager:
            pass
        cog=StaffDirectory(SimpleNamespace(db=self.db))
        bot=SimpleNamespace(db=self.db,get_cog=lambda name:cog if name=='StaffDirectory' else None)
        channel=SimpleNamespace(id=3,send=AsyncMock())
        interaction=SimpleNamespace(
            guild=self.guild,user=Manager(),channel=channel,
            response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.staff_directory.discord.Member',Manager),patch.dict(
            StaffDirectory.preview.__globals__,{'tier':lambda *_args:'manager'}
        ):
            group=StaffListGroup(bot)
            await group.get_command('preview').callback(
                group,interaction,discord.app_commands.Choice(name='Displayed roles',value='roles')
            )
        interaction.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
        result=interaction.followup.send.await_args.kwargs
        self.assertTrue(result['ephemeral'])
        self.assertIn('Private preview only',result['content'])
        self.assertIn('Private preview; nothing was posted',result['embed'].footer.text)
        self.assertFalse(result['allowed_mentions'].users)
        channel.send.assert_not_awaited()
        tracked=await self.db.fetchone('SELECT COUNT(*) AS count FROM staff_list_posts')
        self.assertEqual(tracked['count'],0)

    async def test_post_sends_public_list_and_registers_auto_refresh(self):
        from unittest.mock import patch
        class Manager:
            pass
        channel=SimpleNamespace(id=3,send=AsyncMock(return_value=SimpleNamespace(id=55)))
        interaction=SimpleNamespace(
            guild=self.guild,user=Manager(),channel=channel,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch('cogs.staff_directory.discord.Member',Manager),patch.dict(StaffDirectory.post.__globals__,{'tier':lambda *_args:'manager'}):
            await StaffDirectory(SimpleNamespace(db=self.db)).post(interaction,'roles')
        channel.send.assert_awaited_once()
        kwargs=channel.send.await_args.kwargs
        self.assertEqual(kwargs['embed'].title,'Staff list · roles')
        self.assertFalse(kwargs['allowed_mentions'].users)
        self.assertFalse(kwargs['allowed_mentions'].roles)
        self.assertFalse(kwargs['allowed_mentions'].everyone)
        record=await self.db.fetchone('SELECT * FROM staff_list_posts WHERE message_id=?',('55',))
        self.assertEqual(record['kind'],'roles')
        self.assertGreater(record['next_check'],int(time.time()))
        self.assertIn('checked every 12 hours',interaction.followup.send.await_args.args[0])
