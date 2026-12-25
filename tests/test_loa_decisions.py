import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from core.database import Database, now_iso
from cogs.loa import LOAGroup, LOAReviewView, LOAReviewModal, LOAExtensionModal

class FakeMessage:
    def __init__(self, mid): self.id=mid; self.edit=AsyncMock(); self.jump_url=f'https://example/{mid}'
class FakeChannel:
    def __init__(self, cid):
        self.id=cid; self.messages={}; self._next=cid*1000
        self.send=AsyncMock(side_effect=self._send)
    async def _send(self, **kwargs):
        self._next+=1; m=FakeMessage(self._next); m.sent_kwargs=kwargs; self.messages[m.id]=m; return m
    async def fetch_message(self, mid): return self.messages[int(mid)]

class LOADecisionFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
        self.review=FakeChannel(100); self.decisions=FakeChannel(200)
        self.channels={100:self.review,200:self.decisions}
        self.guild=SimpleNamespace(id=1, get_channel=lambda cid: self.channels.get(int(cid)), fetch_channel=AsyncMock(side_effect=lambda cid: self.channels[int(cid)]))
        self.bot=SimpleNamespace(db=self.db, add_view=MagicMock())
        self.group=LOAGroup(self.bot)
        self.bot.tree=SimpleNamespace(get_command=lambda name: self.group)
        self.group.cfg_channel=AsyncMock(return_value=self.review)
        self.group.decision_channel=AsyncMock(return_value=self.decisions)
        self.group.notify=AsyncMock(return_value=True)
    async def asyncTearDown(self): await self.db.close(); self.tmp.cleanup()
    async def insert(self, status='pending', user='10'):
        rid=await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at) VALUES(?,?,?,?,?,?,?)',('1',user,'2027-01-01','2027-01-03','private reason',status,now_iso()))
        return await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,))
    def interaction(self, uid=99):
        return SimpleNamespace(guild=self.guild, user=SimpleNamespace(id=uid), response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), send_modal=AsyncMock(), edit_message=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))

    async def test_review_message_buttons_then_approve_updates_status_everywhere(self):
        row=await self.insert()
        await self.group.send_review(self.guild,row)
        sent=self.review.messages[int((await self.db.fetchone('SELECT review_message_id FROM loa_applications WHERE id=?',(row['id'],)))['review_message_id'])]
        view=sent.sent_kwargs['view']
        self.assertEqual([c.custom_id for c in view.children],[f"loa:review:accept:{row['id']}",f"loa:review:deny:{row['id']}"])
        self.assertIn('Pending', sent.sent_kwargs['embed'].title)
        reviewer=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await self.group.submit_review(reviewer,row['id'],'approve','Enjoy your break')
        saved=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(row['id'],))
        self.assertEqual(saved['status'],'approved')
        # Original review message is edited in place, buttons removed
        sent.edit.assert_awaited_once(); edit_kwargs=sent.edit.await_args.kwargs
        self.assertIn('Approved', edit_kwargs['embed'].title); self.assertIsNone(edit_kwargs['view'])
        # Decision channel got a reason-free decision message
        self.assertEqual(len(self.decisions.messages),1)
        decision=list(self.decisions.messages.values())[0].sent_kwargs['embed']
        self.assertIn('Approved',decision.title); self.assertNotIn('private reason',str(decision.to_dict()))
        self.assertIn('Approved', reviewer.followup.send.await_args.args[0])
        self.assertIsNotNone(saved['decision_message_id'])

    async def test_deny_and_status_command_shows_decision(self):
        row=await self.insert(); await self.group.send_review(self.guild,row)
        reviewer=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await self.group.submit_review(reviewer,row['id'],'deny','Not now')
        self.assertEqual((await self.db.fetchone('SELECT status FROM loa_applications WHERE id=?',(row['id'],)))['status'],'denied')
        i=self.interaction(uid=10)
        await self.group.get_command('status').callback(self.group,i)
        embed=i.response.send_message.await_args.kwargs['embed']
        self.assertIn('Denied',embed.description)

    async def test_buttons_recheck_manager_and_open_correct_modals(self):
        row=await self.insert(status='cancellation_requested')
        view=LOAReviewView(self.bot,row['id'])
        i=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await view.children[0].callback(i)
        self.assertIsInstance(i.response.send_modal.await_args.args[0],LOAReviewModal)
        row2=await self.insert(status='extension_requested',user='11')
        view2=LOAReviewView(self.bot,row2['id']); i2=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await view2.children[0].callback(i2)
        self.assertIsInstance(i2.response.send_modal.await_args.args[0],LOAExtensionModal)
        row3=await self.insert(status='approved',user='12')
        view3=LOAReviewView(self.bot,row3['id']); i3=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await view3.children[0].callback(i3)
        i3.response.send_modal.assert_not_awaited(); i3.response.edit_message.assert_awaited_once()
        self.assertIsNone(i3.response.edit_message.await_args.kwargs['view'])

    async def test_decision_channel_command_saves_private_destination(self):
        i=self.interaction(); channel=SimpleNamespace(id=200)
        with patch('cogs.loa.manager',AsyncMock(return_value=True)), patch('cogs.loa.staff_channel_safe',AsyncMock(return_value=True)):
            await self.group.get_command('decision-channel').callback(self.group,i,channel)
        saved=await self.db.fetchone('SELECT * FROM loa_decision_settings WHERE guild_id=?',('1',))
        self.assertEqual(saved['channel_id'],'200')
        names={c.name for c in self.group.commands}; self.assertIn('decision-channel',names)


class LOAEndAndBoard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=Database(str(Path(self.tmp.name)/'db')); await self.db.init()
        self.decisions=FakeChannel(200)
        self.guild=SimpleNamespace(id=1,get_channel=lambda cid:self.decisions,fetch_channel=AsyncMock(return_value=self.decisions))
        self.bot=SimpleNamespace(db=self.db,get_guild=lambda gid:self.guild)
        self.group=LOAGroup(self.bot); self.group.decision_channel=AsyncMock(return_value=self.decisions); self.group.notify=AsyncMock(return_value=True)
        from cogs.loa_effects import LOAEffects
        self.bot.tree=SimpleNamespace(get_command=lambda name:self.group)
        self.fx=LOAEffects(self.bot); self.bot.get_cog=lambda name:self.fx if name=='LOAEffects' else None
    async def asyncTearDown(self): await self.db.close(); self.tmp.cleanup()
    def interaction(self):
        return SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=99),response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),followup=SimpleNamespace(send=AsyncMock()))
    async def test_manager_can_end_active_loa_and_board_is_posted(self):
        import datetime
        today=datetime.datetime.now(datetime.timezone.utc).date()
        rid=await self.db.execute('INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?,?)',('1','10',(today-datetime.timedelta(days=1)).isoformat(),(today+datetime.timedelta(days=5)).isoformat(),'private','approved',now_iso(),now_iso()))
        i=self.interaction(); member=SimpleNamespace(id=10)
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await self.group.get_command('end').callback(self.group,i,member,'Returned early')
        row=await self.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,))
        self.assertEqual(row['status'],'ended'); self.assertEqual(row['end_comment'],'Returned early'); self.assertEqual(row['ended_by'],'99')
        self.assertEqual(len(self.decisions.messages),1)
        self.assertIn('Ended',list(self.decisions.messages.values())[0].sent_kwargs['embed'].title)
        self.assertIn('Ended',i.followup.send.await_args.args[0])
    async def test_end_rejects_member_without_active_loa_and_non_manager(self):
        i=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=True)):
            await self.group.get_command('end').callback(self.group,i,SimpleNamespace(id=10),'')
        self.assertIn('No active LOA',i.followup.send.await_args.args[0])
        i2=self.interaction()
        with patch('cogs.loa.manager',AsyncMock(return_value=False)):
            await self.group.get_command('end').callback(self.group,i2,SimpleNamespace(id=10),'')
        self.assertIn('Manager+',i2.response.send_message.await_args.args[0])
    async def test_staff_board_requires_staff_visibility_not_everyone(self):
        from cogs.loa import staff_channel_safe
        class FakeTC: pass
        me=SimpleNamespace(id=999); default=SimpleNamespace(id=1); staff=SimpleNamespace(id=11)
        guild=SimpleNamespace(id=1,me=me,default_role=default,get_role=lambda rid:staff,roles=[],members=[],chunked=True)
        channel=FakeTC(); channel.guild=guild
        perms={id(me):SimpleNamespace(view_channel=True,send_messages=True,embed_links=True),id(default):SimpleNamespace(view_channel=False),id(staff):SimpleNamespace(view_channel=True)}
        channel.permissions_for=lambda who:perms[id(who)]
        cfg={'roles':{'staff_team_role_ids':['11'],'high_staff_role_ids':[],'manager_role_ids':[],'ticket_manager_role_ids':[]}}
        with patch('cogs.loa.discord.TextChannel',FakeTC):
            self.assertTrue(await staff_channel_safe(guild,channel,cfg))
            perms[id(default)]=SimpleNamespace(view_channel=True)
            self.assertFalse(await staff_channel_safe(guild,channel,cfg))

class LOADataLocationTests(unittest.TestCase):
    def test_relative_data_dir_is_anchored_to_project(self):
        import os
        from unittest.mock import patch
        from bot import Bot
        with patch.dict(os.environ,{'DATA_DIR':'data-loa-anchor-test'}):
            b=Bot()
        self.assertTrue(Path(b.db.path).is_absolute())
        self.assertEqual(Path(b.db.path).parent.name,'data-loa-anchor-test')
        self.assertEqual(Path(b.db.path).parent.parent,Path('bot.py').resolve().parent if False else Path(__file__).resolve().parent.parent)
