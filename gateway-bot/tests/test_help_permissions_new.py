import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from cogs.staff import StaffGroup
from cogs.configuration import build_page_embed
from core.config_store import DEFAULT_CONFIG

class HelpPagesTests(unittest.IsolatedAsyncioTestCase):
    async def test_manager_help_covers_current_features_and_limits(self):
        group=StaffGroup(SimpleNamespace(db=None));i=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=42),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.staff.discord.Member',SimpleNamespace),patch('cogs.staff.load_config',AsyncMock(return_value={})),patch('cogs.staff.tier',return_value='manager'):
            await group.get_command('help').callback(group,i)
        e=i.response.send_message.await_args.kwargs['embed'];text=str(e.to_dict())
        for value in ('question-set','reactionrole','health manager-channel','High Staff+','LOA','giveaway creator'):
            self.assertIn(value,text)
        self.assertTrue(i.response.send_message.await_args.kwargs['ephemeral'])
    async def test_config_footer_matches_manager_access(self):
        text=build_page_embed('tickets',DEFAULT_CONFIG).footer.text
        self.assertIn('Manager role',text);self.assertNotIn('operator',text)
    async def test_tickets_page_has_question_buttons(self):
        from cogs.configuration import ConfigPageView
        view=ConfigPageView('tickets',SimpleNamespace(),DEFAULT_CONFIG,SimpleNamespace())
        labels={getattr(c,'label',None) for c in view.children}
        self.assertTrue({'Support questions','Report questions','View questions'} <= labels)
    async def test_question_modal_rechecks_permission_and_panel_identity(self):
        from cogs.configuration import PanelQuestionModal
        from core.config_store import DEFAULT_CONFIG
        from copy import deepcopy
        cfg=deepcopy(DEFAULT_CONFIG);cfg['tickets']['panel_message_general']='12'
        command=SimpleNamespace(callback=AsyncMock());group=SimpleNamespace(get_command=lambda _:command)
        bot=SimpleNamespace(db=None,tree=SimpleNamespace(get_command=lambda _:group))
        modal=PanelQuestionModal(bot,'panel_message_general','12')
        modal.position._value='1';modal.label._value='Your question';modal.style._value='paragraph';modal.required._value='no';modal.limit._value='350'
        i=SimpleNamespace(guild=SimpleNamespace(id=1),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.configuration.can_manage_exact_config',AsyncMock(return_value=True)),patch('cogs.configuration.load_config',AsyncMock(return_value=cfg)):
            await modal.on_submit(i)
        args=command.callback.await_args.args
        self.assertEqual((args[2],args[3],args[4],args[5].value,args[6],args[7]),('12',1,'Your question','paragraph',False,350))
        cfg['tickets']['panel_message_general']='99';command.callback.reset_mock()
        with patch('cogs.configuration.can_manage_exact_config',AsyncMock(return_value=True)),patch('cogs.configuration.load_config',AsyncMock(return_value=cfg)):
            await modal.on_submit(i)
        command.callback.assert_not_awaited();self.assertIn('panel changed',i.response.send_message.await_args.args[0])
