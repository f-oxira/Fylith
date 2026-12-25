import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import discord
from core.database import Database
from cogs.moderation_ui import ModerationView,RoleChanges,page,open_moderation

class FakeRole:
    def __init__(self,id,guild):self.id=id;self.guild=guild
    def is_default(self):return self.id==self.guild.id

class ModerationUITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        self.guild=SimpleNamespace(id=1);self.bot=SimpleNamespace(db=self.db)
        self.interaction=SimpleNamespace(guild=self.guild,user=SimpleNamespace(id=4),response=SimpleNamespace(edit_message=AsyncMock(),send_message=AsyncMock()))
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_add_remove_multiple_are_action_specific(self):
        roles=[FakeRole(10,self.guild),FakeRole(11,self.guild)]
        select=RoleChanges(self.bot,'ban',True);select._values=roles
        await select.callback(self.interaction)
        self.assertEqual([(r['action'],r['role_id']) for r in await self.db.fetchall('SELECT * FROM moderation_permissions ORDER BY role_id')],[('ban','10'),('ban','11')])
        self.assertIn('<@&10>',(await page(self.bot,self.guild,'ban')).fields[0].value)
        self.assertIn('None', (await page(self.bot,self.guild,'mute')).fields[0].value)
        select=RoleChanges(self.bot,'ban',False);select._values=[roles[0]];await select.callback(self.interaction)
        self.assertEqual([r['role_id'] for r in await self.db.fetchall('SELECT * FROM moderation_permissions')],['11'])
        self.assertEqual(len(await self.db.fetchall('SELECT * FROM moderation_config_audit')),3)
    async def test_reject_everyone_before_mutating(self):
        select=RoleChanges(self.bot,'mute',True);select._values=[FakeRole(10,self.guild),FakeRole(1,self.guild)]
        await select.callback(self.interaction)
        self.assertEqual(await self.db.fetchall('SELECT * FROM moderation_permissions'),[])
        self.assertIn('@everyone',self.interaction.response.send_message.await_args.args[0])
    async def test_access_checked_for_open_and_interactions(self):
        with patch('cogs.moderation_ui.permitted',AsyncMock(return_value=False)):
            await open_moderation(self.bot,self.interaction)
            self.assertIn('Only Manager+',self.interaction.response.send_message.await_args.args[0])
            self.interaction.client=SimpleNamespace(runtime=None)
            self.assertFalse(await ModerationView(self.bot).interaction_check(self.interaction))
    async def test_menu_renders_all_controls(self):
        with patch('cogs.moderation_ui.permitted',AsyncMock(return_value=True)):
            await open_moderation(self.bot,self.interaction)
            view=self.interaction.response.send_message.await_args.kwargs['view']
            self.assertEqual(len(view.children),5)
            self.assertEqual(view.children[1].max_values,25);self.assertEqual(view.children[2].max_values,25)
