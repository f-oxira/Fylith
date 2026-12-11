import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from core.database import Database
from core.runtime_control import RuntimeControl
from cogs.tickets import TicketModal,TicketGroup
from cogs.health_monitor import HealthMonitor,operator_command

class FormTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_questions_styles_and_required(self):
        qs=[{'label':'Issue','style':'short','required':1,'max_length':40},{'label':'Details','style':'paragraph','required':0,'max_length':1000}]
        modal=TicketModal('general',None,qs);items=modal.to_dict()['components']
        self.assertEqual(len(items),2);self.assertTrue(modal.children[0].required);self.assertFalse(modal.children[1].required)
        self.assertEqual(modal.children[0].max_length,40);self.assertEqual(modal.children[1].max_length,1000)
    async def test_nonmanager_cannot_configure_questions(self):
        db=SimpleNamespace(execute=AsyncMock());cog=SimpleNamespace(db=db,bot=None)
        group=TicketGroup(name='ticket',description='test',cog=cog)
        i=SimpleNamespace(guild=SimpleNamespace(id=1),user=SimpleNamespace(id=3),response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.tickets.discord.Member',SimpleNamespace),patch('cogs.tickets.load_config',AsyncMock(return_value={})),patch('cogs.tickets.is_manager_plus',return_value=False):
            await group.get_command('question-set').callback(group,i,'123',1,'Question',SimpleNamespace(value='short'),True,100)
        db.execute.assert_not_awaited();self.assertIn('Manager+',i.response.send_message.await_args.args[0])

class HealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_debounce_alerts_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot=SimpleNamespace(runtime=RuntimeControl(tmp),db=SimpleNamespace());c=HealthMonitor(bot)
            await c.record_state('x',True,'problem');self.assertNotIn('x',c.pending)
            await c.record_state('x',True,'problem');self.assertIn('Problem detected',c.pending['x'])
            await c.record_state('x',False,'problem');self.assertTrue(c.states['x']['active'])
            await c.record_state('x',False,'problem');self.assertIn('recovered',c.pending['x'])
    async def test_only_operator_can_configure_health(self):
        bot=SimpleNamespace(get_cog=lambda _:None);m=SimpleNamespace(author=SimpleNamespace(id=123),guild=None,channel=SimpleNamespace(send=AsyncMock()))
        with patch.dict('os.environ',{'BOT_OPERATOR_IDS':'99'}):await operator_command(bot,m,['dm'])
        self.assertIn('Not authorised',m.channel.send.await_args.kwargs['embed'].description)
    async def test_operator_configuration_persists_and_is_audited(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                bot=SimpleNamespace(runtime=RuntimeControl(tmp),db=db)
                cog=HealthMonitor(bot);bot.get_cog=lambda _:cog
                author=SimpleNamespace(id=42,send=AsyncMock())
                msg=SimpleNamespace(author=author,guild=None,channel=SimpleNamespace(send=AsyncMock()))
                with patch.dict('os.environ',{'BOT_OPERATOR_IDS':'42'}):await operator_command(bot,msg,['dm'])
                self.assertEqual(cog.config['mode'],'dm');self.assertEqual(HealthMonitor(bot).config['mode'],'dm')
                row=await db.fetchone("SELECT result FROM su_audit WHERE action='health configuration'");self.assertEqual(row['result'],'completed')
            finally:await db.close()
    async def test_private_channel_rechecked_before_manager_warning(self):
        from core.config_store import DEFAULT_CONFIG
        from copy import deepcopy
        with tempfile.TemporaryDirectory() as tmp:
            db=Database(str(Path(tmp)/'db'));await db.init()
            try:
                bot=SimpleNamespace(runtime=RuntimeControl(tmp),db=db);c=HealthMonitor(bot)
                await db.execute('INSERT INTO manager_health_channels VALUES(?,?)',('1','2'))
                channel=SimpleNamespace(id=2,send=AsyncMock(),permissions_for=lambda _:SimpleNamespace(view_channel=True,send_messages=True,embed_links=True));guild=SimpleNamespace(id=1,me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_channels=False,manage_roles=True)),get_channel=lambda _:channel)
                cfg=deepcopy(DEFAULT_CONFIG);cfg['channels']['general_panel_channel_id']='2'
                with patch('cogs.health_monitor.load_config',AsyncMock(return_value=cfg)),patch('cogs.health_monitor.channel_safe',AsyncMock(return_value=False)):
                    await c.check_guild_permissions(guild)
                channel.send.assert_not_awaited()
            finally:await db.close()
