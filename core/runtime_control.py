"""Runtime availability controls, persisted locally."""
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import discord
from discord import app_commands
from core.checks import is_operator

log=logging.getLogger('bot.runtime')
class RuntimeControl:
    def __init__(self,data_dir):
        self.path=Path(data_dir)/'runtime-state.json'; self.maintenance=False; self.emergency=False
    def load(self):
        if not self.path.exists(): return
        try:
            data=json.loads(self.path.read_text())
            if type(data['maintenance']) is not bool or type(data['emergency']) is not bool: raise ValueError('Invalid runtime flags')
            self.maintenance=data['maintenance'];self.emergency=data['emergency']
        except (OSError, ValueError,KeyError,TypeError):
            self.emergency=True;log.exception('Runtime state unreadable; emergency lock enabled')
    def set(self,key,value):
        if key not in ('maintenance','emergency') or not isinstance(value,bool): raise ValueError('Invalid state')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        data={'maintenance':self.maintenance,'emergency':self.emergency};data[key]=value
        fd,tmp=tempfile.mkstemp(prefix='.runtime-',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w') as f: json.dump(data,f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        setattr(self,key,value)
        if key=='emergency':
            event = f"{datetime.now(timezone.utc).isoformat()} Emergency lockdown {'enabled' if value else 'disabled'}\n"
            log.warning(event.strip())
            try:
                fd=os.open(self.path.parent/'emergency-incidents.log',os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600)
                with os.fdopen(fd,'a') as f: f.write(event);f.flush();os.fsync(f.fileno())
            except OSError: log.exception('Could not persist emergency incident record')
    def blocked(self,user): return (self.maintenance or self.emergency) and not is_operator(user)

async def allow_interaction(interaction):
    state=getattr(interaction.client,'runtime',None)
    if state and state.blocked(interaction.user):
        try:
            if getattr(getattr(interaction,'command',None),'name',None)=='su':
                from cogs.operator_view import OperatorDismiss
                await interaction.response.send_message(embed=discord.Embed(title='Super User',description='The bot is temporarily unavailable.'),view=OperatorDismiss(interaction.user.id,require_operator=False),ephemeral=True)
            else:
                await interaction.response.send_message('The bot is temporarily unavailable. Please try again later.',ephemeral=True)
        except discord.HTTPException: pass
        return False
    return True

class GuardedTree(app_commands.CommandTree):
    async def interaction_check(self,interaction): return await allow_interaction(interaction)

    async def on_error(self, interaction, error):
        """Always turn uncaught slash-command errors into a user-visible response."""
        from core.interaction_errors import report_interaction_error
        await report_interaction_error(interaction, error)
