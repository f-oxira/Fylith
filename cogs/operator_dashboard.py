"""Operator diagnostics and owner-bound dashboard; no role or guild permissions changes."""
import asyncio
import os
import platform
import sys
import time
import discord
from core.checks import is_operator
from core.database import now_iso

VERSION='v28.29-rc1'
CRITICAL_EXTENSIONS={'cogs.tickets','cogs.giveaways','cogs.configuration','cogs.staff','cogs.ticket_ping','cogs.suggestions','cogs.loa','core.logging','core.database','core.runtime_control'}

def reloadable_extensions(bot):
    configured={x.strip() for x in os.getenv('SU_RELOADABLE_EXTENSIONS','').split(',') if x.strip()} | {'cogs.staff_directory'}
    return sorted(x for x in getattr(bot,'extensions',{}) if x in configured and x not in CRITICAL_EXTENSIONS and len(x)<=100)


async def audit(bot, user_id, action, result, target=None):
    await bot.db.execute('INSERT INTO su_audit(operator_id,action,target,result,created_at) VALUES(?,?,?,?,?)',(str(user_id),action,target,result,now_iso()))

def elapsed(bot):
    secs=max(0,int(time.monotonic()-getattr(bot,'operator_start',time.monotonic())))
    d,secs=divmod(secs,86400);h,secs=divmod(secs,3600);m,_=divmod(secs,60)
    return f'{d}d {h}h {m}m'

async def page(bot,name,index=0):
    e=discord.Embed(title=f'Super User · {name.title()}',color=discord.Color.blurple())
    e.set_footer(text='Private operator message · controls expire after 15 minutes')
    if name in ('dashboard','status','info'):
        start=time.perf_counter()
        try: await bot.db.fetchone('SELECT 1');health=f'PASS · {(time.perf_counter()-start)*1000:.1f} ms'
        except Exception: health='FAIL · query unavailable'
        e.description=(f'Online: {"Yes" if bot.is_ready() else "Connecting"}\nUptime: {elapsed(bot)}\n'
          f'Gateway latency: {bot.latency*1000:.0f} ms\nRelease: {VERSION}\n'
          f'Python: {platform.python_version()} · discord.py: {discord.__version__}\n'
          f'Servers: {len(bot.guilds)} · loaded cogs: {len(bot.cogs)}\n'
          f'Background asyncio tasks: {sum(not t.done() for t in asyncio.all_tasks())}\nDatabase: {health}')
    elif name=='ping':
        started=time.perf_counter()
        try:
            await bot.db.fetchone('SELECT 1')
            db_time=f'{(time.perf_counter()-started)*1000:.1f} ms'
        except Exception: db_time='unavailable'
        e.description=f'Gateway latency: {bot.latency*1000:.1f} ms\nDatabase query: {db_time}\nResponse preparation: {(time.perf_counter()-started)*1000:.1f} ms (excludes Discord delivery time)'
    elif name=='servers':
        values=sorted(bot.guilds,key=lambda x:(x.name.casefold(),x.id));count=max(1,(len(values)+9)//10);index=max(0,min(index,count-1))
        def server_line(g):
            owner=getattr(g,'owner',None)
            name=discord.utils.escape_markdown(str(getattr(owner,'display_name','')))[:60]
            return f'{discord.utils.escape_markdown(g.name)[:90]} · `{g.id}` · {g.member_count if g.member_count is not None else "unknown"} members · owner '+(f'{name} ' if name else '')+f'`{g.owner_id}`'
        e.description='\n'.join(server_line(g) for g in values[index*10:(index+1)*10]) or 'No connected servers.'
        e.set_footer(text=f'Page {index+1}/{count} · private operator message')
    elif name=='database':
        t=time.perf_counter()
        try:
            await bot.db.fetchone('SELECT 1');t=(time.perf_counter()-t)*1000
            size=os.path.getsize(bot.db.path) if os.path.isfile(bot.db.path) else None
            counts=[]
            for table in ('tickets','giveaways'):
                r=await bot.db.fetchone(f'SELECT COUNT(*) AS n FROM {table}')
                counts.append(f'{table}: {r["n"]}')
            e.description=f'SQLite: PASS\nQuery: {t:.1f} ms\nMain database file: {size if size is not None else "unknown"} bytes (excluding WAL)\n'+ '\n'.join(counts)
        except Exception: e.description='FAIL · database query unavailable. Check the bot console.'
    elif name=='cogs':
        e.description='Loaded cogs:\n'+ ('\n'.join(f'• {discord.utils.escape_markdown(x)}' for x in sorted(bot.cogs))[:3000] or 'None')
        loaded_modules={c.__class__.__module__ for c in bot.cogs.values()}
        root=os.path.dirname(__file__)
        available={f'cogs.{name[:-3]}' for name in os.listdir(root) if name.endswith('.py') and name != '__init__.py'}
        unloaded=sorted(available-loaded_modules)
        e.add_field(name='Other module files (not necessarily cogs)',value=(', '.join(unloaded)[:1000] or 'None'),inline=False)
        e.add_field(name='Load errors',value='Historical load errors are not tracked. Check diagnostics and the console.',inline=False)
        candidates=reloadable_extensions(bot)
        e.add_field(name='Reloadable extensions',value=(', '.join(candidates)[:1000] if candidates else 'None. Only loaded, explicitly allowlisted non-critical extensions are eligible.'),inline=False)
    elif name=='maintenance':
        e.description=f'Maintenance: **{"enabled" if bot.runtime.maintenance else "disabled"}**\nUse the toggle below and confirm before applying a change.'
    elif name=='audit':
        records=await bot.db.fetchall('SELECT operator_id,action,target,result,created_at FROM su_audit ORDER BY id DESC LIMIT 100')
        count=max(1,(len(records)+9)//10);index=max(0,min(index,count-1))
        e.description='\n'.join(f"{r['created_at']} · `{r['operator_id']}` · {discord.utils.escape_markdown(r['action'])[:80]} · {r['result'][:80]} · target {discord.utils.escape_markdown(r['target'] or 'none')[:80]}" for r in records[index*10:(index+1)*10]) or 'No SU records.'
        e.set_footer(text=f'Page {index+1}/{count} · private operator message')
    elif name=='logs':
        from cogs.operator_monitor import buffer
        records=list(reversed(buffer.entries));count=max(1,(len(records)+9)//10);index=max(0,min(index,count-1))
        e.description='\n'.join(f'{ts} · {severity} · {subsystem} · {summary}' for ts,severity,subsystem,summary in records[index*10:(index+1)*10]) or 'No warnings or errors recorded since startup.'
        e.set_footer(text=f'Page {index+1}/{count} · descriptions are deliberately generic to protect secrets')
    elif name=='commands':
        lines=[
          '**Private use:** `/su` or `/su control:...`; `.su ...` is a visible prefix message in servers.',
          '**Information:** `help`, `dashboard`, `status`, `version`, `uptime`, `servers`.',
          '**Diagnostics:** `diagnostics`, `db`, `tasks`, `cogs`, `logs`, `audit`, `ping`.',
          '**Health alerts:** `health status|dm|off` or `health channel SERVER_ID CHANNEL_ID`.',
          '**Runtime:** `maintenance on|off`, `emergencylock`, `emergencyunlock`, `restart`, `shutdown`.',
          '**Reload:** `reload` opens eligible managed extensions; confirmation is required.',
          '**Counts:** `admin add|remove tickets|gw [SERVER_ID] MEMBER AMOUNT [-000]`.',
          '**Blacklists:** `blacklist [SERVER_ID] tickets|gw add|remove|check user|role ID [reason]`, or `list`.',
          '**Ticket notification roles:** `ping create|remove|list|set|send`; in DMs specify a server ID.',
          '**Separate reaction roles:** `/reactionrole panel|add|remove|list`; Discord role permissions apply.',
          '**Ticket forms:** `/ticket question-set|question-list|question-remove`; Manager+ configures current panel IDs.',
          '**LOA:** `/loa panel|review-channel|decision-channel|role|pending-role|end` are Manager+ LOA commands. `decision-channel` sets a staff-visible LOA board (not @everyone); review messages have Accept/Deny buttons, decisions update the review message, `/loa status` and the board, and `/loa end` ends an active LOA early; duration expiry and early endings clean up markers and post to the board. Pending extensions use a separate role and ` [PENDING]` nickname; dates are UTC. Operator status alone does not permit reading another member’s LOA.',
          '**Visibility:** Discord Integrations permissions may hide commands even from an operator.'
        ]
        count=(len(lines)+4)//5;index=max(0,min(index,count-1));e.description='\n\n'.join(lines[index*5:(index+1)*5]);e.set_footer(text=f'Page {index+1}/{count} · prefix controls with .su or use the /su control option')
    elif name=='tasks':
        tasks=[t for t in asyncio.all_tasks() if not t.done()]
        lines=[]
        for cog_name,cog in bot.cogs.items():
            for attr,value in vars(cog).items():
                if isinstance(value,asyncio.Task) and (attr.endswith('_task') or attr.startswith('_task')):
                    status='cancelled' if value.cancelled() else ('running' if not value.done() else ('failed' if value.exception() else 'finished'))
                    lines.append(f'{discord.utils.escape_markdown(cog_name)} · {attr[:60]} · {status}')
        e.description=(f'{len(tasks)} unfinished asyncio tasks overall. Known cog tasks:\n'+('\n'.join(lines)[:3300] or 'None detected.')+'\nTask arguments and credentials are not displayed.')
    elif name=='version':
        e.description=f'Release: {VERSION}\nPython {platform.python_version()}\ndiscord.py {discord.__version__}\nRuntime: {platform.system()}\nUpdate availability not checked.'
    elif name=='diagnostics':
        checks=[]
        try:
            result=await bot.db.fetchone('PRAGMA quick_check');checks.append('PASS · SQLite integrity' if result and result[0]=='ok' else 'FAIL · SQLite integrity')
        except Exception: checks.append('FAIL · SQLite connectivity or integrity check')
        expected={'Tickets','Giveaways','ConfigDashboard','LogService','TicketPing','StaffDirectory','Suggestions'}
        missing=expected-set(bot.cogs)
        checks.append(('WARNING · missing expected cogs: '+', '.join(sorted(missing))) if missing else 'PASS · expected cogs loaded')
        failures=[]
        for cog_name,cog in bot.cogs.items():
            for key,value in vars(cog).items():
                if isinstance(value,asyncio.Task) and value.done() and not value.cancelled():
                    try:
                        if value.exception() is not None: failures.append(cog_name)
                    except (asyncio.CancelledError,asyncio.InvalidStateError): pass
        checks.append(('FAIL · stopped background tasks: '+', '.join(sorted(set(failures)))) if failures else 'PASS · no detected failed cog tasks')
        checks.append(f'{"WARNING" if bot.runtime.emergency or bot.runtime.maintenance else "PASS"} · runtime: maintenance={bot.runtime.maintenance}, emergency={bot.runtime.emergency}')
        absent=0;permission_warnings=0
        from core.config_store import load_config
        for guild in bot.guilds:
            try:
                cfg=await load_config(bot.db,str(guild.id))
                if not cfg['roles'].get('manager_role_ids') or not cfg['channels'].get('general_panel_channel_id'): absent+=1
                me=guild.me
                if not me or not me.guild_permissions.manage_channels or not me.guild_permissions.view_channel: permission_warnings+=1
            except Exception: absent+=1
        checks.append((f'WARNING · essential role/panel settings missing in {absent} server(s)' if absent else 'PASS · basic manager/panel configuration'))
        checks.append((f'WARNING · Manage Channels/View Channels missing in {permission_warnings} server(s)' if permission_warnings else 'PASS · basic guild permissions'))
        try:
            await bot.http.get_gateway();checks.append('PASS · Discord gateway API reachable')
        except Exception: checks.append('WARNING · Discord gateway API check failed')
        checks.append('WARNING · channel-specific permissions and all task failures cannot be exhaustively inferred')
        e.description='\n'.join(checks)
    return e,index

async def ephemeral_error(interaction, title, description=''):
    from cogs.operator_view import OperatorDismiss
    view=OperatorDismiss(interaction.user.id,require_operator=False)
    embed=discord.Embed(title=title,description=description,color=discord.Color.red())
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed,view=view,ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed,view=view,ephemeral=True)

class ReloadSelect(discord.ui.Select):
    def __init__(self, candidates):
        super().__init__(placeholder='Choose extension to reload',row=3,options=[discord.SelectOption(label=name[:100],value=name) for name in candidates[:25]])
    async def callback(self,interaction):
        view=self.view
        candidate=self.values[0]
        if candidate not in reloadable_extensions(view.bot): return await ephemeral_error(interaction,'Invalid or unavailable extension')
        view.name='cogs';view.reload_pending=candidate
        await audit(view.bot,view.owner,'reload confirmation','requested',candidate)
        await interaction.response.edit_message(embed=discord.Embed(title='Confirm extension reload',description=f'Reload `{candidate}`? Discord.py attempts to restore the previous extension on failure. External side effects cannot always be undone.',color=discord.Color.orange()),view=view)

class Dashboard(discord.ui.View):
    def __init__(self,bot,owner,page_name='dashboard'):
        super().__init__(timeout=900);self.bot=bot;self.owner=owner;self.name=page_name;self.index=0;self.message=None;self.pending=None;self.reload_pending=None
        candidates=reloadable_extensions(bot)
        if candidates: self.add_item(ReloadSelect(candidates))
    async def interaction_check(self,interaction):
        if interaction.user.id != self.owner or not is_operator(interaction.user):
            from cogs.operator_view import OperatorDismiss
            await interaction.response.send_message(embed=discord.Embed(title='Access denied',description='Only the authorised operator who opened this panel can use it.'),view=OperatorDismiss(interaction.user.id,require_operator=False),ephemeral=True)
            return False
        return True
    async def on_error(self,interaction,error,item):
        try: await ephemeral_error(interaction,'Dashboard error','The action failed; check the console.')
        except discord.HTTPException: pass
    async def on_timeout(self):
        self.clear_items()
        if self.message:
            try: await self.message.edit(view=self)
            except discord.HTTPException: pass
    async def show(self,interaction,name=None):
        if name: self.name=name;self.index=0;self.pending=None;self.reload_pending=None
        try:
            # Some diagnostics can require API calls; acknowledge before Discord's
            # interaction deadline, then update the existing dashboard message.
            await interaction.response.defer()
            embed,self.index=await page(self.bot,self.name,self.index)
            await audit(self.bot,self.owner,'dashboard '+self.name,'viewed')
            await interaction.edit_original_response(embed=embed,view=self)
        except Exception:
            await ephemeral_error(interaction,'Dashboard error','Unable to load this page.')
    @discord.ui.select(placeholder='Choose a dashboard page',options=[
        discord.SelectOption(label='Dashboard',value='dashboard'),discord.SelectOption(label='Bot information',value='info'),discord.SelectOption(label='Server statistics',value='servers'),discord.SelectOption(label='Database health',value='database'),discord.SelectOption(label='Error logs',value='logs'),discord.SelectOption(label='Cog management',value='cogs'),discord.SelectOption(label='Maintenance controls',value='maintenance'),discord.SelectOption(label='SU audit history',value='audit'),discord.SelectOption(label='Tasks',value='tasks'),discord.SelectOption(label='Diagnostics',value='diagnostics')])
    async def select(self,interaction,select):
        if select.values[0] not in {'dashboard','info','servers','database','logs','cogs','maintenance','audit','tasks','diagnostics'}: return await ephemeral_error(interaction,'Invalid selection')
        await self.show(interaction,select.values[0])
    @discord.ui.button(label='Previous',style=discord.ButtonStyle.secondary,row=1)
    async def previous(self,interaction,button): self.index=max(0,self.index-1);await self.show(interaction)
    @discord.ui.button(label='Next',style=discord.ButtonStyle.secondary,row=1)
    async def next(self,interaction,button): self.index+=1;await self.show(interaction)
    @discord.ui.button(label='Refresh',style=discord.ButtonStyle.primary,row=1)
    async def refresh(self,interaction,button): await self.show(interaction)
    @discord.ui.button(label='Dismiss',style=discord.ButtonStyle.secondary,row=1)
    async def dismiss(self,interaction,button):
        try: await audit(self.bot,self.owner,'dashboard dismiss','completed')
        except Exception: pass  # Never trap the operator with an undismissable view.
        self.clear_items()
        await interaction.response.defer()
        try: await interaction.delete_original_response()
        except discord.HTTPException: await interaction.edit_original_response(content='Dismissed.',embed=None,view=None)
        self.stop()
    @discord.ui.button(label='Toggle maintenance',style=discord.ButtonStyle.danger,row=2)
    async def toggle(self,interaction,button):
        if self.name!='maintenance': return await ephemeral_error(interaction,'Open Maintenance Controls first')
        self.pending=not self.bot.runtime.maintenance
        e=discord.Embed(title='Confirm maintenance change',description=f'Confirm to {"enable" if self.pending else "disable"} maintenance. No change has been made.',color=discord.Color.orange())
        await audit(self.bot,self.owner,'maintenance confirmation','requested')
        await interaction.response.edit_message(embed=e,view=self)
    @discord.ui.button(label='Confirm change',style=discord.ButtonStyle.success,row=2)
    async def confirm(self,interaction,button):
        if self.name == 'cogs' and self.reload_pending is not None:
            candidate=self.reload_pending;self.reload_pending=None
            if candidate not in reloadable_extensions(self.bot): return await ephemeral_error(interaction,'Extension no longer reloadable')
            from cogs.operator_audit import begin,finish
            audit_id=await begin(self.bot,self.owner,'reload',candidate)
            await interaction.response.defer()
            try:
                await self.bot.reload_extension(candidate)
                await finish(self.bot,audit_id,'completed')
                embed=discord.Embed(title='Reload successful',description=f'Extension `{candidate}` reloaded.')
            except Exception:
                await finish(self.bot,audit_id,'failed')
                embed=discord.Embed(title='Reload failed',description='Discord.py attempted rollback; check the bot console. Verify the extension is healthy.')
            await interaction.edit_original_response(embed=embed,view=self)
            return
        if self.name!='maintenance' or self.pending is None: return await ephemeral_error(interaction,'No change pending')
        desired=self.pending;self.pending=None
        if self.bot.runtime.maintenance == desired: return await self.show(interaction,'maintenance')
        audit_id=None
        try:
            # Store intent first; update the same record on completion.
            from cogs.operator_audit import begin, finish
            audit_id=await begin(self.bot,self.owner,'maintenance',str(desired))
            self.bot.runtime.set('maintenance',desired)
            await finish(self.bot,audit_id,'completed')
        except Exception:
            if audit_id is not None:
                try: await finish(self.bot,audit_id,'failed')
                except Exception: pass
            return await ephemeral_error(interaction,'Maintenance change failed','Check runtime state and the bot console.')
        await self.show(interaction,'maintenance')

async def open_dashboard(bot,message,name,desired=None):
    if not is_operator(message.author): return
    from cogs.operator_audit import begin,finish
    audit_id=await begin(bot,message.author.id,'open '+name)
    try:
        embed,_=await page(bot,name)
        view=Dashboard(bot,message.author.id,name)
        if name == 'maintenance' and desired is not None and desired != bot.runtime.maintenance:
            view.pending=desired
            embed=discord.Embed(title='Confirm maintenance change',description=f'Confirm to {"enable" if desired else "disable"} maintenance. No change has been made.',color=discord.Color.orange())
        interaction=getattr(message,'su_interaction',None)
        if interaction is not None:
            from cogs.operator_view import send_slash_embed
            view.message=await send_slash_embed(message,embed,view)
        else:
            # Prefix messages cannot be ephemeral; DM avoids exposing operator data.
            view.message=await message.author.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        await finish(bot,audit_id,'failed')
        if getattr(message,'su_interaction',None) is not None: raise
        from cogs.operator_view import send_channel_notice
        await send_channel_notice(message,'Could not send a DM. Enable direct messages and retry.')
        return
    except Exception:
        try: await finish(bot,audit_id,'failed')
        except Exception: pass
        raise
    await finish(bot,audit_id,'completed')
    if message.guild and getattr(message,'su_interaction',None) is None:
        from cogs.operator_view import send_channel_notice
        await send_channel_notice(message,'Sent you a private message.')
