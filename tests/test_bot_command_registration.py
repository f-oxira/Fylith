import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import discord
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
                    self.assertIn('fylith',names)
                    fylith=next(command for command in commands if command.name=='fylith')
                    self.assertEqual({command.name for command in fylith.commands},{'status','setup','operator-check'})
                    applications=next(command for command in commands if command.name=='applications')
                    self.assertLessEqual(len(applications.commands),25)
                    self.assertIn('open',{command.name for command in applications.commands})
                    command_paths=[]
                    def visit(command,prefix='',out=None):
                        out=command_paths if out is None else out
                        path=f'{prefix}/{command.name}' if prefix else command.name
                        children=getattr(command,'commands',[])
                        if children:
                            for child in children:visit(child,path,out)
                        else:
                            self.assertIsNotNone(command.callback,path)
                            out.append(path)
                    for command in commands:visit(command)
                    self.assertGreaterEqual(len(command_paths),200)
                    self.assertTrue({'applications/history','ticket/stale','ticket/unclaimed','ticket/mine','gw/history','suggestions/queue','suggestions/mine','event/mine','loa/overlaps','strikes/mine','private-strikes/queue','onboarding/queue','staff-onboarding/queue'} <= set(command_paths))
                    self.assertEqual(len(command_paths),len(set(command_paths)))
                    for command in commands:
                        if isinstance(command,app_commands.Group):
                            self.assertLessEqual(len(command.commands),25,command.name)
                    guild=SimpleNamespace(id=123456789012345678,name='Command registration test')
                    await bot.sync_guild_commands(guild)
                    guild_commands=bot.tree.get_commands(guild=discord.Object(id=guild.id))
                    self.assertEqual({command.name for command in guild_commands},{'admin','stafflist','adminlog'})
                    guild_paths=[]
                    for command in guild_commands:
                        command.to_dict(bot.tree)
                        visit(command,out=guild_paths)
                        if isinstance(command,app_commands.Group):
                            self.assertLessEqual(len(command.commands),25,command.name)
                    self.assertGreater(len(guild_paths),0)
                    self.assertEqual(len(guild_paths),len(set(guild_paths)))
                finally:
                    pending=[task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
                    for task in pending:task.cancel()
                    await asyncio.gather(*pending,return_exceptions=True)
                    if bot.db._conn is not None:await bot.db.close()
                    await bot.close()
