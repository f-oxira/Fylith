import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from cogs.onboarding_config_ui import open_menu,ConfigView
from cogs.staff_onboarding_commands import PanelStyleModal

class OnboardingMenuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(str(Path(self.tmp.name)/'db'));await self.db.init()
        await self.db.execute("INSERT INTO staff_onboarding_settings(guild_id) VALUES('1')")
        await self.db.execute("INSERT INTO staff_onboarding_roles(guild_id,role_id,notebook_category_id) VALUES('1','30','70')")
        self.service=SimpleNamespace(guild_locks={});self.bot=SimpleNamespace(db=self.db,get_cog=lambda _:self.service)
        self.i=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=2),client=SimpleNamespace(runtime=None),response=SimpleNamespace(send_message=AsyncMock()))
    async def asyncTearDown(self):await self.db.close();self.tmp.cleanup()
    async def test_menu_displays_roles_and_rechecks_authorization(self):
        with patch('cogs.onboarding_config_ui.is_manager',AsyncMock(return_value=True)):
            await open_menu(self.bot,self.i)
            embed=self.i.response.send_message.await_args.kwargs['embed']
            self.assertIn('<@&30>',embed.fields[0].value)
            self.assertEqual(len(self.i.response.send_message.await_args.kwargs['view'].children),7)
            self.assertIn('Guided setup progress',{field.name for field in embed.fields})
        with patch('cogs.onboarding_config_ui.is_manager',AsyncMock(return_value=False)):
            self.assertFalse(await ConfigView(self.bot).interaction_check(self.i))
    async def test_panel_style_saves_emoji_and_detects_stale_editor(self):
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_settings')
        self.assertIn('\n\n',row['panel_description'])
        first=PanelStyleModal(self.bot,1,row);stale=PanelStyleModal(self.bot,1,row)
        first.title_input._value='Welcome 🐝';first.description_input._value='Line one\nLine two 🐝'
        stale.title_input._value='Overwritten';stale.description_input._value='Unsafe'
        with patch('cogs.staff_onboarding_commands.is_manager',AsyncMock(return_value=True)):
            await first.on_submit(self.i);await stale.on_submit(self.i)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_settings')
        self.assertEqual((row['panel_title'],row['panel_description']),('Welcome 🐝','Line one\nLine two 🐝'))
        self.assertIn('changed',self.i.response.send_message.await_args.args[0])
