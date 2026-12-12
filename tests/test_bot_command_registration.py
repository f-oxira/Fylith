import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from discord import app_commands
from bot import Bot
from core.runtime_control import GuardedTree


class BotCommandRegistrationSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_hook_registers_unique_commands_without_network_sync(self):
        with tempfile.TemporaryDirectory() as data_dir:
            with patch.dict(os.environ, {'DATA_DIR': data_dir}), patch.object(GuardedTree, 'sync', new=AsyncMock(return_value=[])):
                bot=Bot()
                try:
                    await bot.setup_hook()
                    commands=bot.tree.get_commands()
                    names=[command.name for command in commands]
                    self.assertEqual(len(names),len(set(names)))
                    self.assertIn('onboarding',names)
                    self.assertIn('staff-onboarding',names)
                    self.assertIn('applications',names)
                    applications=next(command for command in commands if command.name=='applications')
                    self.assertLessEqual(len(applications.commands),25)
                    self.assertIn('open',{command.name for command in applications.commands})
                    for command in commands:
                        if isinstance(command,app_commands.Group):
                            self.assertLessEqual(len(command.commands),25,command.name)
                finally:
                    pending=[task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
                    for task in pending:task.cancel()
                    await asyncio.gather(*pending,return_exceptions=True)
                    if bot.db._conn is not None:await bot.db.close()
                    await bot.close()
