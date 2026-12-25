"""Per-command, role-authorised moderation with durable cases and proof logs."""
from __future__ import annotations
import asyncio
import re
from datetime import timedelta
import discord
from discord import app_commands
from discord.ext import commands
from core.config_store import load_config
from core.database import now_epoch

ACTIONS=('mute','unmute','warn','kick','ban','purge')
CHOICES=[app_commands.Choice(name=x.title(),value=x) for x in ACTIONS]
EXAMPLES={'mute':'.mute @user 1h reason','unmute':'.unmute @user reason','warn':'.warn @user reason','kick':'.kick @user reason','ban':'.ban @user reason','purge':'.purge 10 reason'}


def duration_seconds(value):
    match=re.fullmatch(r'([0-9]+)([smhdw])',value.strip().lower())
    if not match:return None
    seconds=int(match.group(1))*{'s':1,'m':60,'h':3600,'d':86400,'w':604800}[match.group(2)]
    return seconds if 1<=seconds<=28*86400 else None


def member_level(member,guild,cfg):
    if member.id==guild.owner_id or member.guild_permissions.administrator:return 3
    held={str(r.id) for r in member.roles}-{str(guild.id)}
    roles=cfg['roles']
    if held & (set(roles['manager_role_ids'])-{str(guild.id)}):return 3
    if held & (set(roles['high_staff_role_ids'])-{str(guild.id)}):return 2
    if held & (set(roles['staff_team_role_ids'])-{str(guild.id)}):return 1
    return 0


def target_problem(guild,actor,target,action=None):
    if target.guild.id!=guild.id:return 'Choose a member of this server.'
    if target.id in (guild.owner_id,actor.id):return 'You cannot moderate yourself or the server owner.'
    if target.guild_permissions.administrator and action in ('mute','unmute'):
        return 'Discord does not permit timeouts on administrators; no role permissions were changed.'
    if actor.id!=guild.owner_id and not actor.top_role>target.top_role:
        return 'You can only moderate members below your highest Discord role.'
    if not guild.me or target.id==guild.me.id or not guild.me.top_role>target.top_role:
        return 'The bot must be above the target in the Discord role hierarchy.'
    return None


def format_duration(seconds):
    units=((604800,'w'),(86400,'d'),(3600,'h'),(60,'m'),(1,'s'))
    return next(f'{seconds//size}{suffix}' for size,suffix in units if seconds%size==0)


def make_embed(case_id,action,target,reason,duration=None,count=None,*,state='complete',extra=None):
    names={'mute':'Muted','unmute':'Unmuted','warn':'Warned','kick':'Kicked','ban':'Banned','purge':'Messages purged'}
    identity=(f'{discord.utils.escape_markdown(str(target))[:170]} · {target.id}' if target else 'Channel moderation')
    detail=names.get(action,action.title())
    if duration is not None:detail+=f' · {format_duration(duration)}'
    if count is not None:detail+=f' · {count} messages'
    if state!='complete':detail+=' · UNCONFIRMED'
    embed=discord.Embed(title=identity,description=detail,color=discord.Color.orange() if state!='complete' else discord.Color.blurple())
    embed.add_field(name='Reason',value=reason[:400],inline=False)
    embed.add_field(name='Case',value=f'#{case_id}',inline=True)
    if extra:embed.add_field(name='Delivery',value=extra[:1000],inline=False)
    embed.set_footer(text=f'Moderation case #{case_id}')
    return embed


def log_channel_problem(guild,channel):
    if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id:return 'Set a valid moderation log text channel with /modconfig log-channel.'
    if not guild.me:return 'Cannot verify the bot member or log-channel permissions.'
    perms=channel.permissions_for(guild.me)
    required=('view_channel','send_messages','embed_links','create_public_threads','send_messages_in_threads')
    if any(not getattr(perms,p,False) for p in required):
        return 'The bot needs View Channel, Send Messages, Embed Links, Create Public Threads and Send Messages in Threads in the moderation log channel.'
    return None


class Moderation(commands.Cog):
    def __init__(self,bot):self.bot,self.db=bot,bot.db;self.locks={}
    async def cog_load(self):
        await self.db.execute_changed("UPDATE moderation_cases SET state='uncertain',last_error='Interrupted Discord operation; inspect before retrying' WHERE state='inflight'")
        await self.db.execute_changed("UPDATE moderation_log_deliveries SET log_state='uncertain',last_error='Interrupted log send; inspect before retrying' WHERE log_state='sending'")
        await self.db.execute_changed("UPDATE moderation_log_deliveries SET thread_state='uncertain',last_error='Interrupted thread creation; inspect before retrying' WHERE thread_state='creating'")

    async def respond(self,ctx,text=None,*,embed=None):
        await ctx.send(content=text,embed=embed,ephemeral=ctx.interaction is not None,allowed_mentions=discord.AllowedMentions.none())

    async def allowed(self,member,action):
        if action not in ACTIONS:return False
        if member.id==member.guild.owner_id:return True
        rows=await self.db.fetchall('SELECT role_id FROM moderation_permissions WHERE guild_id=? AND action=?',(str(member.guild.id),action))
        allowed={str(r['role_id']) for r in rows}-{str(member.guild.id)}
        return bool(allowed & {str(role.id) for role in member.roles})

    async def log_destination(self,guild):
        row=await self.db.fetchone('SELECT log_channel_id FROM moderation_settings WHERE guild_id=?',(str(guild.id),))
        if not row or not row['log_channel_id']:return None,'Set a moderation log channel with /modconfig log-channel before moderating.'
        try:channel=guild.get_channel(int(row['log_channel_id'])) or await guild.fetch_channel(int(row['log_channel_id']))
        except (discord.HTTPException,ValueError,TypeError):return None,'Cannot access the configured moderation log channel.'
        problem=log_channel_problem(guild,channel)
        return (None,problem) if problem else (channel,None)

    async def deliver_log(self,case_id,guild,channel,embed):
        changed=await self.db.execute_changed("UPDATE moderation_log_deliveries SET log_state='sending' WHERE case_id=? AND log_state='pending'",(case_id,))
        if not changed:return 'Log state needs review; do not blindly resend.'
        try:
            message=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
            await self.db.execute_changed("UPDATE moderation_log_deliveries SET log_state='sent',log_message_id=? WHERE case_id=? AND log_state='sending'",(str(message.id),case_id))
        except asyncio.CancelledError:raise
        except Exception:
            await self.db.execute_changed("UPDATE moderation_log_deliveries SET log_state='uncertain',last_error='Log send unconfirmed; inspect channel before retrying' WHERE case_id=? AND log_state='sending'",(case_id,))
            return 'Log delivery unconfirmed. Inspect the log channel and /modcase before retrying; the action may already be complete.'
        await self.db.execute_changed("UPDATE moderation_log_deliveries SET thread_state='creating' WHERE case_id=? AND thread_state='pending'",(case_id,))
        try:
            thread=await message.create_thread(name=f'Proof · case {case_id}',reason=f'Moderation case #{case_id} proof')
            await self.db.execute_changed("UPDATE moderation_log_deliveries SET thread_state='created',thread_id=? WHERE case_id=? AND thread_state='creating'",(str(thread.id),case_id))
        except asyncio.CancelledError:raise
        except Exception:
            await self.db.execute_changed("UPDATE moderation_log_deliveries SET thread_state='uncertain',last_error='Proof thread creation unconfirmed; inspect message before retrying' WHERE case_id=? AND thread_state='creating'",(case_id,))
            return 'Log sent, but proof thread creation is unconfirmed. Inspect the log message before creating a thread.'
        return None

    async def perform(self,ctx,action,target=None,duration=None,reason='',count=None):
        guild=ctx.guild
        if not guild or not isinstance(ctx.author,discord.Member):return await self.respond(ctx,'Use this command in a server.')
        if ctx.interaction is not None and not ctx.interaction.response.is_done():await ctx.defer(ephemeral=True)
        key=(str(guild.id),str(target.id) if target else 'channel:'+str(ctx.channel.id))
        async with self.locks.setdefault(key,asyncio.Lock()):
            await self._perform(ctx,action,target,duration,reason,count)

    async def _perform(self,ctx,action,target,duration,reason,count):
        guild=ctx.guild
        try:actor=await guild.fetch_member(ctx.author.id)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
            return await self.respond(ctx,'Cannot verify your current server roles; no action was taken.')
        if not await self.allowed(actor,action):return await self.respond(ctx,'You do not have an authorised role for this moderation command.')
        if target:
            try:target=await guild.fetch_member(target.id)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
                return await self.respond(ctx,'Cannot verify the target member; no action was taken.')
            error=target_problem(guild,actor,target,action)
            if error:return await self.respond(ctx,error)
        reason=reason.strip()
        if not 1<=len(reason)<=400:return await self.respond(ctx,'Provide a reason between 1 and 400 characters.')
        if action=='mute' and duration is None:return await self.respond(ctx,'Use a duration like 1h, 30m or 7d, up to 28 days.')
        if action=='purge' and (count is None or not 1<=count<=100):return await self.respond(ctx,'Choose between 1 and 100 messages.')
        perms=guild.me.guild_permissions if guild.me else None
        permission={'mute':'moderate_members','unmute':'moderate_members','kick':'kick_members','ban':'ban_members'}.get(action)
        if permission and (not perms or not getattr(perms,permission,False)):
            return await self.respond(ctx,f'The bot needs the Discord {permission.replace("_"," ")} permission.')
        if action=='purge':
            channel_perms=ctx.channel.permissions_for(guild.me) if guild.me else None
            if not channel_perms or not channel_perms.manage_messages or not channel_perms.read_message_history:
                return await self.respond(ctx,'The bot needs Manage Messages and Read Message History in this channel.')
        channel,error=await self.log_destination(guild)
        if error:return await self.respond(ctx,error+' No moderation action was taken.')
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                cur=c.execute("INSERT INTO moderation_cases(guild_id,actor_id,target_id,action,reason,duration_seconds,channel_id,state,created_at) VALUES(?,?,?,?,?,?,?,'inflight',?)",(str(guild.id),str(actor.id),str(target.id) if target else None,action,reason,duration,str(ctx.channel.id),now_epoch()))
                ident=cur.lastrowid
                c.execute('INSERT INTO moderation_log_deliveries(case_id,guild_id,log_channel_id) VALUES(?,?,?)',(ident,str(guild.id),str(channel.id)))
                c.commit()
            except Exception:c.rollback();raise
        audit_reason=f'{action} by {actor.id} · case {ident}: {reason}'[:512]
        state='complete';extra=None;actual_count=None
        if action=='warn':
            await self.db.execute_changed("UPDATE moderation_cases SET state='complete' WHERE id=? AND state='inflight'",(ident,))
            try:
                await target.send(f'You received a warning in {guild.name}. Reason: {reason}',allowed_mentions=discord.AllowedMentions.none())
                extra='Warning DM sent.'
            except asyncio.CancelledError:raise
            except Exception:extra='Warning DM could not be confirmed; tell them separately if needed.'
        else:
            try:
                if action=='mute':await target.timeout(timedelta(seconds=duration),reason=audit_reason)
                elif action=='unmute':await target.timeout(None,reason=audit_reason)
                elif action=='kick':await target.kick(reason=audit_reason)
                elif action=='ban':await guild.ban(target,reason=audit_reason,delete_message_seconds=0)
                elif action=='purge':actual_count=len(await ctx.channel.purge(limit=count,reason=audit_reason))
                else:raise ValueError('Unknown action')
                await self.db.execute_changed("UPDATE moderation_cases SET state='complete' WHERE id=? AND state='inflight'",(ident,))
            except asyncio.CancelledError:raise
            except Exception:
                state='uncertain';extra='Discord action unconfirmed; inspect Discord and its audit log before retrying.'
                await self.db.execute_changed("UPDATE moderation_cases SET state='uncertain',last_error='Discord action unconfirmed; inspect before retrying' WHERE id=? AND state='inflight'",(ident,))
        embed=make_embed(ident,action,target,reason,duration,actual_count,state=state,extra=extra)
        log_embed=embed.copy()
        log_embed.add_field(name='Moderator',value=f'{discord.utils.escape_markdown(str(actor))[:170]} · {actor.id}',inline=False)
        log_embed.add_field(name='Command channel',value=f'<#{ctx.channel.id}>',inline=False)
        log_issue=await self.deliver_log(ident,guild,channel,log_embed)
        if log_issue:embed.add_field(name='Log / proof',value=log_issue,inline=False)
        await self.respond(ctx,embed=embed)

    @commands.hybrid_command(name='mute',description='Timeout a member')
    async def mute(self,ctx,member:discord.Member,duration:str,*,reason:str):await self.perform(ctx,'mute',member,duration_seconds(duration),reason)
    @commands.hybrid_command(name='unmute',description='Remove a member timeout')
    async def unmute(self,ctx,member:discord.Member,*,reason:str):await self.perform(ctx,'unmute',member,reason=reason)
    @commands.hybrid_command(name='warn',description='Record a warning for a member')
    async def warn(self,ctx,member:discord.Member,*,reason:str):await self.perform(ctx,'warn',member,reason=reason)
    @commands.hybrid_command(name='kick',description='Kick a member')
    async def kick(self,ctx,member:discord.Member,*,reason:str):await self.perform(ctx,'kick',member,reason=reason)
    @commands.hybrid_command(name='ban',description='Ban a member')
    async def ban(self,ctx,member:discord.Member,*,reason:str):await self.perform(ctx,'ban',member,reason=reason)
    @commands.hybrid_command(name='purge',description='Delete up to 100 messages')
    async def purge(self,ctx,count:int,*,reason:str):await self.perform(ctx,'purge',reason=reason,count=count)

    @app_commands.command(name='modcase',description='Privately inspect a moderation case')
    async def modcase(self,interaction:discord.Interaction,case_id:int):
        guild=interaction.guild
        if not guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Use this in a server.',ephemeral=True)
        try:member=await guild.fetch_member(interaction.user.id)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return await interaction.response.send_message('Cannot verify your current server roles.',ephemeral=True)
        cfg=await load_config(self.db,str(guild.id));level=member_level(member,guild,cfg)
        row=await self.db.fetchone('SELECT * FROM moderation_cases WHERE guild_id=? AND id=?',(str(guild.id),case_id))
        if not row or (level<3 and (row['actor_id']!=str(member.id) or not await self.allowed(member,row['action']))):
            return await interaction.response.send_message('Case not found or you are not authorised to view it.',ephemeral=True)
        delivery=await self.db.fetchone('SELECT * FROM moderation_log_deliveries WHERE case_id=? AND guild_id=?',(case_id,str(guild.id)))
        text=f"Case #{row['id']} · {row['action']} · {row['state']}\nActor: {row['actor_id']} · Target: {row['target_id'] or 'channel'}\nReason: {row['reason']}"
        if row['last_error']:text+=f"\n{row['last_error']}"
        if delivery:
            text+=f"\nLog: {delivery['log_state']} · message: {delivery['log_message_id'] or 'unknown'} · thread: {delivery['thread_state']} · ID: {delivery['thread_id'] or 'unknown'}"
            if delivery['last_error']:text+=f"\n{delivery['last_error']}"
        await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    async def cog_command_error(self,ctx,error):
        if isinstance(error,commands.UserInputError):
            name=getattr(getattr(ctx,'command',None),'name','')
            example=EXAMPLES.get(name)
            await self.respond(ctx,'Invalid arguments.'+(f' Example: {example}' if example else ''))
        else:
            await self.respond(ctx,'Moderation command failed. Check the audit record and Discord before retrying.')


class ModerationConfig(app_commands.Group):
    def __init__(self,bot):super().__init__(name='modconfig',description='Configure moderation roles and logging');self.bot=bot;self.db=bot.db
    async def permitted(self,interaction):
        guild=interaction.guild
        if not guild or not isinstance(interaction.user,discord.Member):return False
        try:member=await guild.fetch_member(interaction.user.id)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return False
        return member_level(member,guild,await load_config(self.db,str(guild.id)))>=3

    @app_commands.command(name='menu',description='Open the interactive moderation configuration menu')
    async def menu(self,interaction:discord.Interaction):
        from cogs.moderation_ui import open_moderation
        await open_moderation(self.bot,interaction)

    @app_commands.command(name='role',description='Add or remove a role for one moderation command')
    @app_commands.choices(command=CHOICES)
    @app_commands.describe(command='The one command to configure',role='Role to authorise',enabled='True adds the role; false removes it')
    async def role(self,interaction:discord.Interaction,command:app_commands.Choice[str],role:discord.Role,enabled:bool):
        if not await self.permitted(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can configure moderation.',ephemeral=True)
        guild=interaction.guild
        if command.value not in ACTIONS or role.guild.id!=guild.id or role.is_default():return await interaction.response.send_message('Choose a valid command and server role other than @everyone.',ephemeral=True)
        gid=str(guild.id)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                if enabled:c.execute('INSERT OR IGNORE INTO moderation_permissions(guild_id,action,role_id) VALUES(?,?,?)',(gid,command.value,str(role.id)))
                else:c.execute('DELETE FROM moderation_permissions WHERE guild_id=? AND action=? AND role_id=?',(gid,command.value,str(role.id)))
                c.execute('INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)',(gid,str(interaction.user.id),'role_add' if enabled else 'role_remove',command.value+':'+str(role.id),now_epoch()));c.commit()
            except Exception:c.rollback();raise
        await interaction.response.send_message(f"Role {'added to' if enabled else 'removed from'} {command.value}. Other moderation commands are unchanged.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='log-channel',description='Set the channel for moderation logs and proof threads')
    async def log_channel(self,interaction:discord.Interaction,channel:discord.TextChannel):
        if not await self.permitted(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can configure moderation.',ephemeral=True)
        problem=log_channel_problem(interaction.guild,channel)
        if problem:return await interaction.response.send_message(problem,ephemeral=True)
        gid=str(interaction.guild.id)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT INTO moderation_settings(guild_id,log_channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET log_channel_id=excluded.log_channel_id',(gid,str(channel.id)))
                c.execute('INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)',(gid,str(interaction.user.id),'log_channel',str(channel.id),now_epoch()));c.commit()
            except Exception:c.rollback();raise
        await interaction.response.send_message('Moderation log channel saved. Proof threads inherit channel access: review who can see the channel before use.',ephemeral=True)

    @app_commands.command(name='pending',description='Inspect moderation cases with unresolved logs or proof threads')
    async def pending(self,interaction:discord.Interaction):
        if not await self.permitted(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can inspect moderation delivery.',ephemeral=True)
        rows=await self.db.fetchall("""SELECT d.case_id,d.log_state,d.thread_state,d.log_channel_id,d.log_message_id,c.state
            FROM moderation_log_deliveries d JOIN moderation_cases c ON c.id=d.case_id
            WHERE d.guild_id=? AND (d.log_state!='sent' OR d.thread_state!='created' OR c.state!='complete')
            ORDER BY d.case_id DESC LIMIT 25""",(str(interaction.guild.id),))
        lines=[f"Case #{r['case_id']}: action {r['state']}, log {r['log_state']}, thread {r['thread_state']}; channel {r['log_channel_id']}, message {r['log_message_id'] or 'unknown'}" for r in rows]
        text=('\n'.join(lines) if lines else 'No unresolved moderation deliveries.')
        text+='\nInspect Discord and /modcase before retrying any action, log or thread: an unconfirmed request may have succeeded.'
        await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='history',description='View recent moderation permission and log-channel changes (Manager/admin)')
    async def history(self,interaction:discord.Interaction):
        if not await self.permitted(interaction):
            return await interaction.response.send_message('Only the configured Manager role, server owner, or Discord Administrator can inspect moderation configuration history.',ephemeral=True)
        rows=await self.db.fetchall(
            'SELECT actor_id,action,target,created_at FROM moderation_config_audit WHERE guild_id=? ORDER BY id DESC LIMIT 20',
            (str(interaction.guild.id),),
        )
        lines=[]
        for row in rows:
            try:stamp=int(row['created_at'])
            except (TypeError,ValueError):stamp=0
            when=f'<t:{stamp}:R>' if stamp>0 else 'unknown time'
            actor=str(row['actor_id'] or 'unknown')[:24]
            action=str(row['action'] or 'change').replace('_',' ')[:60]
            target=' '.join(str(row['target'] or '—').split())[:140]
            lines.append(f'{when} · <@{actor}> · {action} · `{target}`')
        description='\n'.join(lines) if lines else 'No moderation configuration changes are recorded.'
        if len(description)>3900:
            description=description[:3880].rsplit('\n',1)[0]+'\n… (older entries omitted)'
        embed=discord.Embed(
            title='Moderation configuration history',
            description=description,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text='Latest 20 changes. This records role authorization and the moderation log destination.')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='status',description='Show command roles and moderation log channel')
    async def status(self,interaction:discord.Interaction):
        if not await self.permitted(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can configure moderation.',ephemeral=True)
        gid=str(interaction.guild.id)
        rows=await self.db.fetchall('SELECT action,role_id FROM moderation_permissions WHERE guild_id=? ORDER BY action,role_id',(gid,))
        settings=await self.db.fetchone('SELECT log_channel_id FROM moderation_settings WHERE guild_id=?',(gid,))
        lines=[f"{action}: "+(', '.join('<@&'+r['role_id']+'>' for r in rows if r['action']==action) or 'No roles configured') for action in ACTIONS]
        text='\n'.join(lines)+f"\nLog channel: {('<#'+settings['log_channel_id']+'>') if settings and settings['log_channel_id'] else 'Not configured'}\nThe server owner may use every command; other members need an explicitly configured role."
        await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
