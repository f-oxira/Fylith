"""Best-effort, rate-limited operator and manager health notifications."""
import asyncio
import json
import logging
import os
import shutil
import time
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands
from core.checks import is_operator,operator_ids,is_manager_plus
from core.config_store import load_config
from cogs.operator_audit import begin,finish
from cogs.operator_view import su_reply
from cogs.loa import channel_safe

log=logging.getLogger('bot.health')

class HealthMonitor(commands.Cog):
    def __init__(self,bot):
        self.bot=bot;self.db=bot.db;self.task=None;self.config={'mode':'off'};self.states={};self.pending={};self.permission_state={};self.last_error_notice=0;self.seen_errors=0
        self.path=Path(bot.runtime.path).parent/'operator-health.json'
        try:
            if self.path.exists():
                data=json.loads(self.path.read_text())
                if data.get('mode') in ('off','dm','channel'):self.config=data
        except (OSError,ValueError,TypeError):log.warning('Invalid health alert configuration; alerts disabled')
    def save(self,data):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        import tempfile
        fd,tmp=tempfile.mkstemp(prefix='.health-',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w') as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        self.config=data
    async def cog_load(self):self.task=asyncio.create_task(self.loop())
    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
    async def loop(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.check()
                await asyncio.sleep(60)
            except asyncio.CancelledError:return
            except Exception:
                log.exception('Health monitor check failed');await asyncio.sleep(60)
    async def send_operator(self,text):
        if not self.bot.is_ready():return False
        mode=self.config.get('mode')
        embed=discord.Embed(title='Bot health alert',description=text,color=discord.Color.orange())
        if mode=='off':return True
        if mode=='dm':
            delivered=False
            for uid in operator_ids():
                try:
                    user=self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                    await user.send(embed=embed,allowed_mentions=discord.AllowedMentions.none());delivered=True
                except discord.HTTPException:log.warning('Unable to DM a health alert to an operator')
            return delivered
        if mode=='channel':
            try:
                guild=self.bot.get_guild(int(self.config['guild_id']))
                channel=guild.get_channel(int(self.config['channel_id'])) if guild else None
                if not channel:return False
                ids=sorted(operator_ids());mentions=' '.join(f'<@{uid}>' for uid in ids)
                await channel.send(content=mentions or None,embed=embed,allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[discord.Object(id=x) for x in ids],replied_user=False))
                return True
            except (discord.HTTPException,KeyError,ValueError):return False
        return False
    async def record_state(self,key,bad,label):
        state=self.states.setdefault(key,{'active':False,'bad':0,'good':0})
        state['bad']=state['bad']+1 if bad else 0;state['good']=state['good']+1 if not bad else 0
        if bad and not state['active'] and state['bad']>=2:
            state['active']=True;self.pending[key]=f'Problem detected: {label}.'
        elif not bad and state['active'] and state['good']>=2:
            state['active']=False
            prior=self.pending.get(key)
            self.pending[key]=(f'{prior} Now recovered: {label}.' if prior else f'Recovered: {label}.')
    async def check(self):
        ready=self.bot.is_ready()
        await self.record_state('gateway',not ready,'Discord gateway disconnected')
        latency=getattr(self.bot,'latency',0)
        await self.record_state('latency',bool(ready and latency>0.5),'gateway latency above 500 ms')
        try:await self.db.fetchone('SELECT 1');bad_db=False
        except Exception:bad_db=True
        await self.record_state('database',bad_db,'database query failure')
        try:
            usage=shutil.disk_usage(self.path.parent)
            await self.record_state('disk',usage.total>0 and usage.free/usage.total<0.05,'storage has less than 5% free space')
        except OSError: pass
        from cogs.operator_monitor import buffer
        if buffer.error_count>self.seen_errors and time.monotonic()-self.last_error_notice>=900:
            self.pending['errors']='One or more bot errors were recorded; inspect the private SU logs and console.'
            self.seen_errors=buffer.error_count;self.last_error_notice=time.monotonic()
        failed=False
        for cog in self.bot.cogs.values():
            for value in vars(cog).values():
                if isinstance(value,asyncio.Task) and value.done() and not value.cancelled():
                    try:failed=failed or value.exception() is not None
                    except (asyncio.CancelledError,asyncio.InvalidStateError):pass
        await self.record_state('tasks',failed,'a detected background task failed')
        if ready:
            for key,text in list(self.pending.items()):
                if await self.send_operator(text):self.pending.pop(key,None)
            if not bad_db:
                for guild in self.bot.guilds:
                    try:await self.check_guild_permissions(guild)
                    except Exception:log.exception('Permission health check failed for guild %s',guild.id)
    async def check_guild_permissions(self,guild):
        cfg=await load_config(self.db,str(guild.id));me=guild.me
        if not me:return
        missing=[]
        tickets_enabled=bool(cfg['channels'].get('general_panel_channel_id') or cfg['channels'].get('staff_panel_channel_id'))
        if tickets_enabled and not me.guild_permissions.manage_channels:missing.append('Manage Channels (tickets)')
        mappings=await self.db.fetchall('SELECT DISTINCT channel_id FROM reaction_roles WHERE guild_id=?',(str(guild.id),))
        if mappings and not me.guild_permissions.manage_roles:missing.append('Manage Roles (reaction roles)')
        for key in ('general_panel_channel_id','staff_panel_channel_id','giveaway_announcement_channel_id','ticket_created_log_channel_id','ticket_log_channel_id','winner_ticket_log_channel_id'):
            value=cfg['channels'].get(key)
            if value:
                target=guild.get_channel(int(value))
                if target is None:missing.append(key+' channel missing');continue
                p=target.permissions_for(me)
                if not p.view_channel or not p.send_messages or not p.embed_links:missing.append(key+' View Channel/Send Messages/Embed Links')
        for mapping in mappings:
            target=guild.get_channel(int(mapping['channel_id']))
            if target is None:missing.append('reaction role channel missing');continue
            p=target.permissions_for(me)
            if not p.view_channel or not p.read_message_history:missing.append('reaction role channel View Channel/Read Message History')
        status=tuple(sorted(set(missing)))
        await self.record_state('permissions:'+str(guild.id),bool(status),f'permissions issue in server {guild.id}')
        row=await self.db.fetchone('SELECT channel_id FROM manager_health_channels WHERE guild_id=?',(str(guild.id),))
        if not row:return
        channel=guild.get_channel(int(row['channel_id']))
        if not await channel_safe(guild,channel,cfg):return
        old=self.permission_state.get(guild.id)
        if status==old:return
        if old is None and not status:self.permission_state[guild.id]=status;return
        text='Missing or unavailable: '+', '.join(status) if status else 'Previously reported permission issues have recovered.'
        try:
            await channel.send(embed=discord.Embed(title='Bot permission health',description=text[:3900]),allowed_mentions=discord.AllowedMentions.none())
            self.permission_state[guild.id]=status
        except discord.HTTPException:log.warning('Could not deliver manager permission warning')

class HealthGroup(app_commands.Group):
    def __init__(self,bot):super().__init__(name='health',description='Configure private manager permission warnings');self.bot=bot
    @app_commands.command(name='manager-channel',description='Set a private Manager+ permission-warning channel')
    async def manager_channel(self,i:discord.Interaction,channel:discord.TextChannel):
        if not i.guild or not isinstance(i.user,discord.Member):return await i.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(i.guild.id))
        if not is_manager_plus(i.user,cfg):return await i.response.send_message('Manager+ only.',ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        if not await channel_safe(i.guild,channel,cfg):return await i.followup.send('The channel must be verifiably private to Manager+ and Discord administrators. Check channel permissions and the Server Members intent.',ephemeral=True)
        perms=channel.permissions_for(i.guild.me)
        if not perms.view_channel or not perms.send_messages or not perms.embed_links:return await i.followup.send('I need View Channel, Send Messages and Embed Links in this channel.',ephemeral=True)
        await self.bot.db.execute('INSERT INTO manager_health_channels VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id',(str(i.guild.id),str(channel.id)))
        self.bot.get_cog('HealthMonitor').permission_state.pop(i.guild.id,None)
        await self.bot.log_event(i.guild,'health_channel_configured',f'<@{i.user.id}> configured manager permission alerts.')
        await i.followup.send('Private manager permission-warning channel configured.',ephemeral=True)
    @app_commands.command(name='disable',description='Disable manager permission warnings')
    async def disable(self,i:discord.Interaction):
        if not i.guild or not isinstance(i.user,discord.Member):return await i.response.send_message('Server only.',ephemeral=True)
        if not is_manager_plus(i.user,await load_config(self.bot.db,str(i.guild.id))):return await i.response.send_message('Manager+ only.',ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        await self.bot.db.execute('DELETE FROM manager_health_channels WHERE guild_id=?',(str(i.guild.id),))
        await self.bot.log_event(i.guild,'health_channel_disabled',f'<@{i.user.id}> disabled manager permission alerts.')
        await i.followup.send('Manager permission warnings disabled.',ephemeral=True)

async def operator_command(bot,message,args):
    if not is_operator(message.author):return await su_reply(message,'Not authorised.')
    cog=bot.get_cog('HealthMonitor')
    if not cog:return await su_reply(message,'Health monitor is not available.')
    if not args or args==['status']:
        from cogs.operator_dashboard import audit
        await audit(bot,message.author.id,'health status','viewed')
        return await su_reply(message,'Health alerts: '+cog.config.get('mode','off')+'. Configure with `.su health dm`, `.su health channel SERVER_ID CHANNEL_ID`, or `.su health off`.')
    if args==['off']:cfg={'mode':'off'}
    elif args==['dm']:cfg={'mode':'dm'}
    elif len(args)==3 and args[0]=='channel' and args[1].isdigit() and args[2].isdigit():
        guild=bot.get_guild(int(args[1]));channel=guild.get_channel(int(args[2])) if guild else None
        if not isinstance(channel,discord.TextChannel):return await su_reply(message,'Choose a text channel in a connected server using server ID and channel ID.')
        cfg={'mode':'channel','guild_id':args[1],'channel_id':args[2]}
    else:return await su_reply(message,'Use `.su health status|dm|off` or `.su health channel SERVER_ID CHANNEL_ID`.')
    aid=await begin(bot,message.author.id,'health configuration',cfg['mode'])
    try:
        cog.save(cfg);cog.states.clear();cog.pending.clear()
        await finish(bot,aid,'completed')
    except Exception:
        try:await finish(bot,aid,'failed')
        except Exception:pass
        return await su_reply(message,'Could not save or audit the health configuration. Check current state.')
    await su_reply(message,'Health alerts configured: '+cfg['mode']+'.'+(' Channel messages are visible to everyone with access to that channel; restrict it in Discord.' if cfg['mode']=='channel' else ''))
