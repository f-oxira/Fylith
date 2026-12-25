"""Private leave-of-absence applications and opt-in role/nickname automation."""
import datetime
from contextlib import asynccontextmanager
import logging
import discord
from discord import app_commands
from core.config_store import load_config
from core.checks import member_has_any_role, manager_plus_roles, high_staff_plus_roles
from core.database import now_iso
from core.loa_state import ACTIVE_SQL, ENDABLE_SQL, OPEN_SQL
from core.interaction_errors import SafeModal, SafeView

log=logging.getLogger('bot.loa')

async def manager(interaction, db):
    g=interaction.guild; u=interaction.user
    if not g or not isinstance(u,discord.Member): return False
    if u.id==g.owner_id or u.guild_permissions.administrator: return True
    cfg=await load_config(db,str(g.id))
    return member_has_any_role(u,[str(r.id) for r in manager_plus_roles(g,cfg)])

async def can_apply(interaction, db):
    """Check live staff status both before opening and when submitting a modal."""
    if not interaction.guild or not isinstance(interaction.user, discord.Member) or interaction.user.bot:
        return False
    cfg = await load_config(db, str(interaction.guild.id))
    user=interaction.user; guild=interaction.guild
    if user.id==guild.owner_id or user.guild_permissions.administrator:return True
    return member_has_any_role(user,cfg['roles']['staff_team_role_ids']) or member_has_any_role(user,[str(r.id) for r in high_staff_plus_roles(guild,cfg)])

async def channel_safe(guild, channel, cfg):
    """Fail closed if any non-manager member can see this channel.

    Checking effective permissions catches member-specific overwrites and combinations
    of roles. Member cache must be complete; administrators are Discord-unrestrictable.
    """
    if not isinstance(channel,discord.TextChannel) or channel.guild.id != guild.id: return False
    if guild.me is None or channel.permissions_for(guild.default_role).view_channel: return False
    bot_perms=channel.permissions_for(guild.me)
    if not all(getattr(bot_perms,p,False) for p in ('view_channel','send_messages','embed_links')): return False
    if not guild.chunked:
        try: await guild.chunk(cache=True)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError): return False
    if not guild.chunked: return False
    managers={str(r.id) for r in manager_plus_roles(guild,cfg)}
    for role in guild.roles:
        if role.id == guild.default_role.id or str(role.id) in managers or role.permissions.administrator: continue
        if channel.permissions_for(role).view_channel: return False
    for member in guild.members:
        if member.id==guild.owner_id or member.id==guild.me.id or member.guild_permissions.administrator: continue
        if member_has_any_role(member,managers): continue
        if channel.permissions_for(member).view_channel: return False
    return True


async def staff_channel_safe(guild, channel, cfg):
    """Require a private board that all current staff can actually view."""
    if not isinstance(channel,discord.TextChannel) or channel.guild.id != guild.id or guild.me is None: return False
    mine=channel.permissions_for(guild.me)
    if not (mine.view_channel and mine.send_messages and mine.embed_links): return False
    if channel.permissions_for(guild.default_role).view_channel: return False
    role_ids=[]
    for key in ('staff_team_role_ids','high_staff_role_ids','manager_role_ids','ticket_manager_role_ids'):
        role_ids.extend(str(x) for x in cfg.get('roles',{}).get(key,[]))
    roles=[guild.get_role(int(role_id)) for role_id in dict.fromkeys(role_ids) if role_id.isdigit()]
    if not any(role is not None and channel.permissions_for(role).view_channel for role in roles):return False
    if not guild.chunked:
        try:await guild.chunk(cache=True)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return False
    if not guild.chunked:return False
    staff_ids=set(role_ids)
    staff_ids.update(str(r.id) for r in high_staff_plus_roles(guild,cfg))
    for member in guild.members:
        if member.bot:continue
        if member_has_any_role(member,staff_ids) and not channel.permissions_for(member).view_channel:return False
    return True

import asyncio

def parse_date(value):
    """Accept ISO or UK day/month/year; store dates canonically as ISO."""
    if not isinstance(value,str): return None
    value=value.strip()
    try:
        if len(value)==10 and value[4]=='-' and value[7]=='-':
            parsed=datetime.date.fromisoformat(value)
            return parsed if value==parsed.isoformat() else None
        if len(value)==10 and value[2]=='/' and value[5]=='/':
            day,month,year=value.split('/')
            if not (day.isascii() and month.isascii() and year.isascii() and day.isdigit() and month.isdigit() and year.isdigit()): return None
            return datetime.date(int(year),int(month),int(day))
    except (ValueError,TypeError):
        return None
    return None

@asynccontextmanager
async def _no_lock():
    yield

STATUS_LABELS={'pending':'⏳ Pending','approved':'✅ Approved','denied':'❌ Denied','cancelled':'🚫 Cancelled','extension_requested':'⏳ Extension requested','cancellation_requested':'⏳ Cancellation requested','ended':'🏁 Ended'}
STATUS_COLORS={'pending':discord.Color.orange(),'approved':discord.Color.green(),'denied':discord.Color.red(),'cancelled':discord.Color.dark_grey(),'extension_requested':discord.Color.orange(),'cancellation_requested':discord.Color.orange(),'ended':discord.Color.dark_grey()}
ACTIONABLE_STATUSES=('pending','extension_requested','cancellation_requested')

def status_label(status):
    return STATUS_LABELS.get(status,status.replace('_',' ').title())

def render(row, *, detailed=True):
    e=discord.Embed(title=f"LOA #{row['id']} · {status_label(row['status'])}",color=STATUS_COLORS.get(row['status'],discord.Color.blurple()))
    e.description=f"Member: <@{row['user_id']}>\nDates: {row['start_date']} to {row['end_date']}\nStatus: **{status_label(row['status'])}**"
    if 'ended_by' in row.keys() and row['ended_by']: e.add_field(name='Ended by',value=f"<@{row['ended_by']}>",inline=True)
    if row['reviewer_id']:
        e.add_field(name='Reviewed by',value=f"<@{row['reviewer_id']}>",inline=True)
    if row['reviewed_at']:
        e.add_field(name='Reviewed at',value=str(row['reviewed_at'])[:100],inline=True)
    if detailed:
        e.add_field(name='Reason',value=row['reason'][:1000],inline=False)
        if row['review_comment']: e.add_field(name='Reviewer comment',value=row['review_comment'][:1000],inline=False)
        if row['request_note']: e.add_field(name='Member request',value=row['request_note'][:1000],inline=False)
        if 'end_comment' in row.keys() and row['end_comment']: e.add_field(name='End comment',value=row['end_comment'][:1000],inline=False)
    return e

def decision_render(row):
    e=discord.Embed(title=f"LOA #{row['id']} · {status_label(row['status'])}",color=STATUS_COLORS.get(row['status'],discord.Color.blurple()))
    e.description=(f"Member: <@{row['user_id']}>\nDates: {row['start_date']} to {row['end_date']}\n"
                   f"Decision status: **{status_label(row['status'])}**\nAll staff can use this board to see who is currently on LOA." )
    if 'event_type' in row.keys() and row['event_type']: e.add_field(name='Decision',value=row['event_type'],inline=False)
    if row['reviewer_id']: e.add_field(name='Reviewed by',value=f"<@{row['reviewer_id']}>",inline=True)
    if row['reviewed_at']: e.add_field(name='Reviewed at',value=str(row['reviewed_at'])[:100],inline=True)
    if row['status']=='ended' and row['end_cause']:
        cause={'duration':'Reached the end of its duration','early':'Ended early by a manager','duplicate':'Duplicate ended; the newest open LOA was kept','extension_denied':'Extension denied after the original end date'}.get(row['end_cause'],'Ended')
        e.add_field(name='How it ended',value=cause,inline=False)
    e.set_footer(text='Staff LOA board · Private LOA reason is not included.')
    return e

class LOAApplyView(SafeView):
    def __init__(self,bot):
        super().__init__(timeout=None);self.bot=bot
    @discord.ui.button(label='Apply for LOA',style=discord.ButtonStyle.primary,custom_id='loa:apply')
    async def apply(self,interaction,button):
        group=self.bot.tree.get_command('loa')
        if group is None:return await interaction.response.send_message('LOA is unavailable. Ask a manager to check the bot.',ephemeral=True)
        await group.get_command('apply').callback(group,interaction)

class LOAApplicationModal(SafeModal, title='Private LOA application'):
    start = discord.ui.TextInput(label='Start date (YYYY-MM-DD or DD/MM/YYYY)', max_length=10)
    end = discord.ui.TextInput(label='End date (YYYY-MM-DD or DD/MM/YYYY)', max_length=10)
    reason = discord.ui.TextInput(label='Reason', style=discord.TextStyle.paragraph, max_length=1000)
    def __init__(self, group):
        super().__init__(timeout=600)
        self.group=group
    async def on_submit(self, interaction):
        await self.group.preview_application(interaction,self.start.value,self.end.value,self.reason.value)
    async def on_error(self,interaction,error):
        await super().on_error(interaction,error)

class LOAPreview(SafeView):
    def __init__(self,group,owner_id,start,end,reason):
        super().__init__(timeout=600)
        self.group=group;self.owner_id=owner_id;self.start=start;self.end=end;self.reason=reason
        self.used=False
    @discord.ui.button(label='Submit application',style=discord.ButtonStyle.success)
    async def submit(self,interaction,button):
        if interaction.user.id != self.owner_id: return await interaction.response.send_message('Only the applicant can submit this preview.',ephemeral=True)
        if self.used: return await interaction.response.send_message('This preview has already been used.',ephemeral=True)
        self.used=True
        await self.group.submit_application(interaction,self.start,self.end,self.reason)
        self.stop()
    @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if interaction.user.id != self.owner_id: return await interaction.response.send_message('Only the applicant can cancel this preview.',ephemeral=True)
        self.used=True
        await interaction.response.edit_message(content='Application cancelled; nothing was submitted.',embed=None,view=None)
        self.stop()

class LOARequestModal(SafeModal, title='Private LOA request'):
    note = discord.ui.TextInput(label='Reason or requested extension details',style=discord.TextStyle.paragraph,max_length=1000)
    def __init__(self,group,application_id,action):
        super().__init__(timeout=600);self.group=group;self.application_id=application_id;self.action=action
    async def on_submit(self,interaction):
        await self.group.submit_request(interaction,self.application_id,self.action,self.note.value)
    async def on_error(self,interaction,error):
        await super().on_error(interaction,error)

class LOAReviewModal(SafeModal, title='Private LOA review'):
    comment=discord.ui.TextInput(label='Reviewer comment (optional)',style=discord.TextStyle.paragraph,max_length=1000,required=False)
    def __init__(self,group,application_id,decision):
        super().__init__(timeout=600);self.group=group;self.application_id=application_id;self.decision=decision
    async def on_submit(self,interaction):
        await self.group.submit_review(interaction,self.application_id,self.decision,self.comment.value)

class LOAExtensionModal(SafeModal, title='Private LOA extension review'):
    new_end=discord.ui.TextInput(label='New end date (YYYY-MM-DD or DD/MM/YYYY)',max_length=10)
    comment=discord.ui.TextInput(label='Reviewer comment (optional)',style=discord.TextStyle.paragraph,max_length=1000,required=False)
    def __init__(self,group,application_id):
        super().__init__(timeout=600);self.group=group;self.application_id=application_id
    async def on_submit(self,interaction):
        await self.group.submit_extension(interaction,self.application_id,self.new_end.value,self.comment.value)

class LOAReviewView(SafeView):
    """Persistent Accept/Deny controls attached to an LOA review message."""
    def __init__(self,bot,application_id):
        super().__init__(timeout=None)
        self.bot=bot;self.application_id=int(application_id)
        accept=discord.ui.Button(label='Accept',style=discord.ButtonStyle.success,custom_id=f'loa:review:accept:{self.application_id}')
        deny=discord.ui.Button(label='Deny',style=discord.ButtonStyle.danger,custom_id=f'loa:review:deny:{self.application_id}')
        accept.callback=self._accept;deny.callback=self._deny
        self.add_item(accept);self.add_item(deny)
    async def _accept(self,interaction): await self._open(interaction,'approve')
    async def _deny(self,interaction): await self._open(interaction,'deny')
    async def _open(self,interaction,decision):
        if not interaction.guild: return await interaction.response.send_message('Server only.',ephemeral=True)
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        group=self.bot.tree.get_command('loa') if getattr(self.bot,'tree',None) else None
        if group is None: return await interaction.response.send_message('LOA review is unavailable. Ask a manager to check the bot.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(interaction.guild.id),self.application_id))
        if row is None: return await interaction.response.send_message('Application not found.',ephemeral=True)
        if row['status'] not in ACTIONABLE_STATUSES:
            # Refresh the clicked message so stale buttons cannot make it look pending.
            try: await interaction.response.edit_message(embed=render(row,detailed=False),view=None)
            except discord.HTTPException: await interaction.response.send_message(f"This LOA is already decided: {status_label(row['status'])}.",ephemeral=True)
            return
        if row['status']=='extension_requested' and decision=='approve':
            return await interaction.response.send_modal(LOAExtensionModal(group,self.application_id))
        return await interaction.response.send_modal(LOAReviewModal(group,self.application_id,decision))

class ActiveLOAListView(SafeView):
    """Public pages are re-queried so ended LOAs disappear on navigation."""
    def __init__(self,group,guild_id,page=0):
        super().__init__(timeout=None);self.group=group;self.guild_id=guild_id;self.page=page
    async def show(self,interaction,delta):
        if not interaction.guild or interaction.guild.id!=self.guild_id or not await manager(interaction,self.group.bot.db):
            return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        embed,page,total=await self.group.active_list_embed(self.guild_id,self.page+delta)
        self.page=page;self.previous.disabled=page<=0;self.next.disabled=page>=total-1
        await interaction.response.edit_message(embed=embed,view=self,allowed_mentions=discord.AllowedMentions.none())
        msg=getattr(interaction,'message',None)
        if msg is not None:
            await self.group.bot.db.execute_changed('UPDATE loa_public_lists SET page=?,content_hash=? WHERE guild_id=? AND message_id=?',(page,self.group.list_hash(embed),str(self.guild_id),str(msg.id)))
    @discord.ui.button(label='Previous',style=discord.ButtonStyle.secondary,custom_id='loa:list:previous')
    async def previous(self,interaction,button):await self.show(interaction,-1)
    @discord.ui.button(label='Next',style=discord.ButtonStyle.secondary,custom_id='loa:list:next')
    async def next(self,interaction,button):await self.show(interaction,1)

class LOAResetConfirm(SafeView):
    """Private, single-use confirmation; permissions are checked again on click."""
    def __init__(self,group,guild_id,actor_id,user_id=None):
        super().__init__(timeout=120)
        self.group=group;self.guild_id=int(guild_id);self.actor_id=int(actor_id)
        self.user_id=None if user_id is None else int(user_id);self.used=False
    async def allowed(self,interaction):
        if not interaction.guild or interaction.guild.id!=self.guild_id or interaction.user.id!=self.actor_id:
            await interaction.response.send_message('Only the manager who opened this confirmation can use it.',ephemeral=True);return False
        if not await manager(interaction,self.group.bot.db):
            await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True);return False
        return True
    @discord.ui.button(label='Confirm permanent reset',style=discord.ButtonStyle.danger)
    async def confirm(self,interaction,button):
        if not await self.allowed(interaction):return
        if self.used:return await interaction.response.send_message('This confirmation has already been used.',ephemeral=True)
        self.used=True;self.stop()
        await interaction.response.edit_message(content='Reset in progress. Creating a database backup first…',view=None)
        await self.group.perform_reset(interaction,self.user_id)
    @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if not await self.allowed(interaction):return
        if self.used:return await interaction.response.send_message('This confirmation has already been used.',ephemeral=True)
        self.used=True;self.stop()
        await interaction.response.edit_message(content='LOA reset cancelled. No data was deleted.',view=None)

class LOAResetAllGroup(app_commands.Group):
    @app_commands.command(name='all',description='Reset every member’s LOA data in this server (Manager+)')
    async def all(self,interaction:discord.Interaction):
        await self.owner.open_reset_confirmation(interaction,None)

class LOAResetUserGroup(app_commands.Group):
    @app_commands.command(name='reset',description='Reset one user’s LOA data in this server (Manager+)')
    @app_commands.rename(member='user')
    async def reset(self,interaction:discord.Interaction,member:discord.User):
        await self.owner.open_reset_confirmation(interaction,member.id)

class LOAGroup(app_commands.Group):
    reset = LOAResetAllGroup(name='reset',description='Reset LOA data in this server')
    user = LOAResetUserGroup(name='user',description='Manage a user’s LOA data')
    def __init__(self,bot):
        super().__init__(name='loa',description='Private leave of absence applications');self.bot=bot;self._delivery_lock=asyncio.Lock();self._review_delivery_lock=asyncio.Lock();self._list_lock=asyncio.Lock()
        self.get_command('reset').owner=self;self.get_command('user').owner=self
    async def open_reset_confirmation(self,interaction,user_id):
        if not await manager(interaction,self.bot.db):
            return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        gid=str(interaction.guild.id)
        where='guild_id=?'+(' AND user_id=?' if user_id is not None else '')
        args=(gid,str(user_id)) if user_id is not None else (gid,)
        row=await self.bot.db.fetchone('SELECT COUNT(*) AS n FROM loa_applications WHERE '+where,args)
        who=f'<@{user_id}>' if user_id is not None else '**every member in this server**'
        text=(f'Permanently delete all LOA application and history records for {who} in this server? '
              f'Currently {row["n"]} record(s) match; the reset applies to whatever matches when confirmed. '
              'The bot will create a private database backup first. Existing LOA settings and Discord messages remain, '
              'and role/nickname cleanup will be attempted and retried if necessary. Backups and existing messages can still contain deleted data. '
              'Other servers are unaffected. This cannot be undone in Discord. Confirm within two minutes.')
        view=LOAResetConfirm(self,interaction.guild.id,interaction.user.id,user_id)
        await interaction.response.send_message(text,view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    async def perform_reset(self,interaction,user_id):
        gid=str(interaction.guild.id);effects=getattr(self.bot,'get_cog',lambda _:None)('LOAEffects')
        try:
            # Match worker order: effects, review delivery, then decision delivery.
            # This prevents queued review/decision messages being sent after deletion.
            async with (effects._lock if effects is not None else _no_lock()):
                async with self._review_delivery_lock:
                    async with self._delivery_lock:
                        result=await self.bot.db.reset_loa_data(gid,user_id)
        except Exception:
            log.exception('LOA reset aborted for guild %s by %s',gid,interaction.user.id)
            return await interaction.followup.send('Reset failed before completion. No deletion was committed; check the console and ensure the database backup location is writable.',ephemeral=True)
        log.warning('LOA reset by %s in guild %s; target %s; %s applications removed',interaction.user.id,gid,'all' if user_id is None else user_id,result['applications'])
        try:
            lists_ok=await self.refresh_public_lists(gid)
        except Exception:
            lists_ok=False;log.exception('Could not refresh LOA lists after reset')
        cleanup_ok=False
        if effects is not None:
            cleanup_ok=True
            try:
                today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
                async with effects._lock:
                    for uid in result['users']:
                        try:await effects.reconcile_person(interaction.guild,uid,today)
                        except Exception:
                            cleanup_ok=False;log.exception('LOA reset cleanup failed for a member; tracking remains for retry')
            except Exception:
                cleanup_ok=False;log.exception('LOA reset cleanup failed; effect records remain for retry')
        where='guild_id=?'+(' AND user_id=?' if user_id is not None else '')
        args=(gid,str(user_id)) if user_id is not None else (gid,)
        try:
            a=await self.bot.db.fetchone('SELECT COUNT(*) AS n FROM loa_effects WHERE '+where,args)
            b=await self.bot.db.fetchone('SELECT COUNT(*) AS n FROM loa_pending_effects WHERE '+where,args)
            remaining=a['n']+b['n']
        except Exception:
            remaining=None;log.exception('Could not read LOA reset cleanup status after committed deletion')
        parts=[f"Reset committed for this server: deleted {result['applications']} LOA application/history record(s), {result['reminders']} reminder record(s), and {result['outbox']} queued or historical decision event(s). A private database backup was created first."]
        if not cleanup_ok:parts.append('Role/nickname cleanup was not verified; tracking is retained for retry. Check /loa automation and bot logs.')
        elif remaining is None:parts.append('The deletion was committed, but cleanup status could not be read; check /loa automation and logs.')
        elif remaining:parts.append(f'Role/nickname cleanup still has {remaining} tracked item(s); check /loa automation. The bot will retry where possible.')
        else:parts.append('No tracked role/nickname cleanup remains; Discord state was not independently verified.')
        if not lists_ok:parts.append('A public LOA list could not be refreshed; the bot will retry.')
        parts.append('LOA setup, old Discord messages and backups remain; other servers were not reset.')
        await interaction.followup.send(' '.join(parts),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    async def cfg_channel(self,guild):
        row=await self.bot.db.fetchone('SELECT channel_id FROM loa_settings WHERE guild_id=?',(str(guild.id),))
        if not row: return None
        channel=guild.get_channel(int(row['channel_id']))
        cfg=await load_config(self.bot.db,str(guild.id))
        return channel if await channel_safe(guild,channel,cfg) else None
    async def decision_channel(self,guild):
        row=await self.bot.db.fetchone('SELECT channel_id FROM loa_decision_settings WHERE guild_id=?',(str(guild.id),))
        if not row: return None
        channel=guild.get_channel(int(row['channel_id']))
        if channel is None:
            try: channel=await guild.fetch_channel(int(row['channel_id']))
            except (discord.HTTPException,AttributeError): return None
        cfg=await load_config(self.bot.db,str(guild.id))
        return channel if await staff_channel_safe(guild,channel,cfg) else None
    async def send_review(self,guild,row):
        # Durable retry is keyed by the tracked message ID; serialize to avoid
        # simultaneous initial delivery and worker delivery in one process.
        async with self._review_delivery_lock:
            row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(guild.id),row['id']))
            if row is None or row['status'] not in ACTIONABLE_STATUSES:return False
            if row['review_message_id']:return True
            channel=await self.cfg_channel(guild)
            if channel is None:return False
            view=LOAReviewView(self.bot,row['id'])
            try:
                message=await channel.send(embed=render(row),view=view,allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.warning('LOA review delivery failed in guild %s',guild.id)
                return False
            try:
                changed=await self.bot.db.execute_changed("UPDATE loa_applications SET review_channel_id=?,review_message_id=? WHERE guild_id=? AND id=? AND status=? AND review_message_id IS NULL",(str(channel.id),str(message.id),str(guild.id),row['id'],row['status']))
                if changed:
                    add_view=getattr(self.bot,'add_view',None)
                    if add_view is not None:
                        try:add_view(view,message_id=message.id)
                        except (TypeError,ValueError):pass
                else:
                    current=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(guild.id),row['id']))
                    if current is not None:
                        await message.edit(embed=render(current,detailed=False),view=None,allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                log.exception('Could not record or refresh LOA review message in guild %s',guild.id)
                return False
            return True
    async def deliver_pending_reviews(self):
        rows=await self.bot.db.fetchall("SELECT * FROM loa_applications WHERE status IN ('pending','extension_requested','cancellation_requested') AND review_message_id IS NULL ORDER BY id")
        for row in rows:
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None:continue
            try:await self.send_review(guild,row)
            except Exception:log.exception('LOA review notification failed; will retry')
    async def restore_review_views(self):
        add_view=getattr(self.bot,'add_view',None)
        if add_view is None: return
        rows=await self.bot.db.fetchall("SELECT id,review_message_id FROM loa_applications WHERE review_message_id IS NOT NULL AND status IN ('pending','extension_requested','cancellation_requested')")
        for row in rows:
            try: add_view(LOAReviewView(self.bot,row['id']),message_id=int(row['review_message_id']))
            except (TypeError,ValueError): continue
    async def update_review_message(self,guild,row):
        if not row['review_channel_id'] or not row['review_message_id']: return False
        try:
            channel=guild.get_channel(int(row['review_channel_id']))
            if channel is None: channel=await guild.fetch_channel(int(row['review_channel_id']))
            message=await channel.fetch_message(int(row['review_message_id']))
            view=LOAReviewView(self.bot,row['id']) if row['status'] in ACTIONABLE_STATUSES else None
            safe=await self.cfg_channel(guild)
            # If permissions/config changed, never re-send private fields there.
            detailed=bool(safe is not None and safe.id==channel.id)
            await message.edit(embed=render(row,detailed=detailed),view=view,allowed_mentions=discord.AllowedMentions.none())
            return True
        except (discord.HTTPException,AttributeError,TypeError,ValueError):
            log.warning('Could not update LOA review message in guild %s',guild.id)
            return False
    async def send_decision(self,guild,row):
        channel=await self.decision_channel(guild)
        if channel is None: return False
        try:
            embed=decision_render(row)
            if row['status']=='ended' and row['end_cause']:
                effect=await self.bot.db.fetchone('SELECT last_error FROM loa_effects WHERE guild_id=? AND user_id=?',(str(guild.id),row['user_id']))
                pending_effect=await self.bot.db.fetchone('SELECT last_error FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(str(guild.id),row['user_id']))
                today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
                other=await self.bot.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND reviewed_at IS NOT NULL AND ((status IN ('approved','cancellation_requested') AND end_date>=?) OR status='extension_requested') LIMIT 1",(str(guild.id),row['user_id'],today))
                if (effect and effect['last_error']) or (pending_effect and pending_effect['last_error']): cleanup='Cleanup needs attention; managers can check /loa automation. The bot will retry.'
                elif other: cleanup='Another accepted LOA may still require a nickname or role marker.'
                elif effect or pending_effect: cleanup='Cleanup is still being reconciled; managers can check /loa automation.'
                else: cleanup='No tracked LOA role/nickname cleanup is outstanding.'
                embed.add_field(name='Role and nickname',value=cleanup,inline=False)
            message=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning('LOA decision delivery failed in guild %s',guild.id)
            return False
        try: await self.bot.db.execute('UPDATE loa_applications SET decision_channel_id=?,decision_message_id=? WHERE guild_id=? AND id=?',(str(channel.id),str(message.id),str(guild.id),row['id']))
        except Exception: log.exception('Could not record LOA decision message in guild %s',guild.id)
        return True
    async def deliver_pending_decisions(self,guild=None):
        """Retry reason-free decision snapshots; serialise senders to reduce duplicates."""
        async with self._delivery_lock:
            if guild is None:
                rows=await self.bot.db.fetchall('SELECT * FROM loa_decision_outbox WHERE sent_at IS NULL ORDER BY id')
            else:
                rows=await self.bot.db.fetchall('SELECT * FROM loa_decision_outbox WHERE sent_at IS NULL AND guild_id=? ORDER BY id',(str(guild.id),))
            for event in rows:
                target=guild if guild is not None else self.bot.get_guild(int(event['guild_id']))
                if target is None:continue
                snapshot=dict(event);snapshot['id']=event['application_id'];snapshot['end_cause']=None
                try:
                    if await self.send_decision(target,snapshot):
                        await self.bot.db.execute_changed('UPDATE loa_decision_outbox SET sent_at=? WHERE id=? AND sent_at IS NULL',(now_iso(),event['id']))
                except Exception:log.exception('LOA decision notice delivery failed; will retry')

    async def publish_decision(self,guild,application_id):
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(guild.id),application_id))
        if row is None: return (False,False,None)
        updated=await self.update_review_message(guild,row)
        await self.deliver_pending_decisions(guild)
        event=await self.bot.db.fetchone('SELECT sent_at FROM loa_decision_outbox WHERE application_id=? ORDER BY id DESC LIMIT 1',(application_id,))
        return (updated,bool(event and event['sent_at']),row)
    async def refresh_effects(self,guild=None):
        """Apply/remove LOA role and nickname markers now, rather than waiting."""
        effects=getattr(self.bot,'get_cog',lambda _:None)('LOAEffects')
        if effects is None:return False
        try:
            await effects.reconcile()
            return True
        except Exception:
            log.exception('Immediate LOA effects refresh failed')
            return False
    async def send_end_reminders(self):
        """Send once per UTC calendar threshold, without including the private reason."""
        today=datetime.datetime.now(datetime.timezone.utc).date()
        rows=await self.bot.db.fetchall("SELECT id,guild_id,user_id,end_date FROM loa_applications WHERE status IN ('approved','extension_requested','cancellation_requested') AND end_date>=? AND end_date<=?",(today.isoformat(),(today+datetime.timedelta(days=3)).isoformat()))
        for row in rows:
            date=parse_date(row['end_date'])
            if date is None:
                log.warning('Ignoring LOA %s reminder with invalid end date',row['id']);continue
            days=(date-today).days
            if days not in (1,3): continue
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None: continue
            text=f"LOA #{row['id']} ends on {row['end_date']} ({days} day{'s' if days!=1 else ''} remaining)."
            for recipient in ('member','review'):
                sent=await self.bot.db.fetchone('SELECT 1 FROM loa_reminders WHERE application_id=? AND end_date=? AND days_before=? AND recipient=?',(row['id'],row['end_date'],days,recipient))
                if sent: continue
                ok=False
                if recipient=='member':
                    ok=await self.notify(guild,row['user_id'],text)
                else:
                    channel=await self.cfg_channel(guild)
                    if channel:
                        try:
                            await channel.send(embed=discord.Embed(title='Upcoming LOA end',description=f"<@{row['user_id']}> · {text}"),allowed_mentions=discord.AllowedMentions.none())
                            ok=True
                        except discord.HTTPException: log.warning('LOA reminder delivery failed in guild %s',guild.id)
                if ok:
                    await self.bot.db.execute('INSERT OR IGNORE INTO loa_reminders(application_id,end_date,days_before,recipient,sent_at) VALUES(?,?,?,?,?)',(row['id'],row['end_date'],days,recipient,now_iso()))

    async def notify(self,guild,uid,text):
        member=guild.get_member(int(uid))
        if not member:
            try: member=await guild.fetch_member(int(uid))
            except discord.HTTPException: return False
        try:
            await member.send(embed=discord.Embed(title='LOA update',description=text,color=discord.Color.blurple()),allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException: return False
    @app_commands.command(name='panel',description='Post a staff LOA application panel')
    async def panel(self,interaction:discord.Interaction,channel:discord.TextChannel):
        if not await manager(interaction,self.bot.db):return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        embed=discord.Embed(title='Staff leave of absence',description='Staff can use the button below to submit an LOA application privately. Dates and reason are shown only to the applicant and authorised reviewers. Approval is required.',color=discord.Color.blurple())
        try: message=await channel.send(embed=embed,view=LOAApplyView(self.bot),allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:return await interaction.followup.send('Could not post the LOA panel. Check View Channel, Send Messages and Embed Links.',ephemeral=True)
        await interaction.followup.send(f'LOA panel posted: {message.jump_url}',ephemeral=True)

    @app_commands.command(name='role',description='Configure the role used for approved active LOAs')
    @app_commands.describe(role='Existing server role for LOA',confirm_privileged='Confirm a role with server or channel permissions (Discord administrator required)')
    async def role(self,interaction:discord.Interaction,role:discord.Role,confirm_privileged:bool=False):
        if not await manager(interaction,self.bot.db):return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        guild=interaction.guild;user=interaction.user
        if not user.guild_permissions.manage_roles and user.id!=guild.owner_id:return await interaction.response.send_message('Discord Manage Roles is required to configure the LOA role.',ephemeral=True)
        if user.id!=guild.owner_id and role>=user.top_role:return await interaction.response.send_message('The LOA role must be below your highest role.',ephemeral=True)
        from cogs.loa_effects import loa_role_policy
        try: privileged=loa_role_policy(guild,role)
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        fingerprint='loa-role-v1'
        if privileged and (not user.guild_permissions.administrator or not confirm_privileged):return await interaction.response.send_message('A Discord administrator must explicitly confirm a role granting server or channel permissions.',ephemeral=True)
        pending_role=await self.bot.db.fetchone('SELECT role_id FROM loa_pending_role_config WHERE guild_id=?',(str(guild.id),))
        if pending_role and pending_role['role_id']==str(role.id):return await interaction.response.send_message('Choose different roles for LOA and pending extensions.',ephemeral=True)
        active=await self.bot.db.fetchone("SELECT 1 FROM loa_effects WHERE guild_id=? AND role_id NOT IN ('0',?) LIMIT 1",(str(guild.id),str(role.id)))
        if active:return await interaction.response.send_message('Cannot change the LOA role while tracked effects still need cleanup. Wait for those LOAs to finish and resolve any automation issues first.',ephemeral=True)
        await self.bot.db.execute('INSERT INTO loa_role_config VALUES(?,?,?) ON CONFLICT(guild_id) DO UPDATE SET role_id=excluded.role_id,policy_hash=excluded.policy_hash',(str(guild.id),str(role.id),fingerprint))
        await interaction.response.send_message('LOA role configured. Approved active LOAs will be reconciled automatically; end dates are inclusive in UTC. The bot also needs Manage Nicknames and sufficient role hierarchy.',ephemeral=True)

    @app_commands.command(name='pending-role',description='Configure the role for pending LOA extensions')
    @app_commands.describe(role='Existing role for pending extensions',confirm_privileged='Confirm permission-granting role (Discord administrator required)')
    async def pending_role(self,interaction:discord.Interaction,role:discord.Role,confirm_privileged:bool=False):
        if not await manager(interaction,self.bot.db):return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        guild=interaction.guild;user=interaction.user;gid=str(guild.id)
        if not user.guild_permissions.manage_roles and user.id!=guild.owner_id:return await interaction.response.send_message('Discord Manage Roles is required to configure the pending-extension role.',ephemeral=True)
        if user.id!=guild.owner_id and role>=user.top_role:return await interaction.response.send_message('The pending-extension role must be below your highest role.',ephemeral=True)
        from cogs.loa_effects import loa_role_policy
        try: privileged=loa_role_policy(guild,role)
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        if privileged and (not user.guild_permissions.administrator or not confirm_privileged):return await interaction.response.send_message('A Discord administrator must explicitly confirm a role granting server or channel permissions.',ephemeral=True)
        normal=await self.bot.db.fetchone('SELECT role_id FROM loa_role_config WHERE guild_id=?',(gid,))
        if normal and normal['role_id']==str(role.id):return await interaction.response.send_message('Choose different roles for LOA and pending extensions.',ephemeral=True)
        active=await self.bot.db.fetchone("SELECT 1 FROM loa_pending_effects WHERE guild_id=? AND role_id NOT IN ('0',?) LIMIT 1",(gid,str(role.id)))
        if active:return await interaction.response.send_message('Cannot change the pending-extension role while existing tracked roles need cleanup.',ephemeral=True)
        await self.bot.db.execute('INSERT INTO loa_pending_role_config(guild_id,role_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET role_id=excluded.role_id',(gid,str(role.id)))
        await interaction.response.send_message('Pending-extension role configured. It is added when an extension is requested and removed when decided or ended.',ephemeral=True)

    @app_commands.command(name='automation',description='View LOA automation issues privately (Manager+)')
    async def automation(self,interaction:discord.Interaction):
        if not await manager(interaction,self.bot.db):return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        rows=await self.bot.db.fetchall("SELECT user_id,role_state,nick_state,last_error FROM loa_effects WHERE guild_id=? AND (last_error IS NOT NULL OR role_state='uncertain' OR nick_state='uncertain') ORDER BY user_id LIMIT 25",(str(interaction.guild.id),))
        pending=await self.bot.db.fetchall("SELECT user_id,role_state,last_error FROM loa_pending_effects WHERE guild_id=? AND (last_error IS NOT NULL OR role_state='uncertain') ORDER BY user_id LIMIT 25",(str(interaction.guild.id),))
        lines=[f"<@{r['user_id']}> · role {r['role_state']} · nickname {r['nick_state']} · {r['last_error'] or 'review required'}" for r in rows]
        lines += [f"<@{r['user_id']}> · pending-extension role {r['role_state']} · {r['last_error'] or 'review required'}" for r in pending]
        text='\n'.join(lines) or 'No recorded automation issues.'
        await interaction.response.send_message(embed=discord.Embed(title='LOA automation',description=text[:4000]),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-automation',description='Clear a reviewed LOA automation issue (Manager+)')
    @app_commands.describe(member='Member whose markers you have checked manually',confirm='Confirm manual review and cleanup')
    async def resolve_automation(self,interaction:discord.Interaction,member:discord.Member,confirm:bool):
        if not await manager(interaction,self.bot.db):return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        if not confirm:return await interaction.response.send_message('Check the member’s LOA role and nickname manually, then use confirm:true.',ephemeral=True)
        today=datetime.datetime.now(datetime.timezone.utc).date().isoformat();gid=str(interaction.guild.id);uid=str(member.id)
        active=await self.bot.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND reviewed_at IS NOT NULL AND ((status IN ('approved','cancellation_requested') AND end_date>=?) OR status='extension_requested')",(gid,uid,today))
        if active:return await interaction.response.send_message('Resolve the active LOA first; automation tracking cannot be cleared while it is active.',ephemeral=True)
        n=await self.bot.db.execute_changed('DELETE FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        n+=await self.bot.db.execute_changed('DELETE FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        await interaction.response.send_message('Automation tracking cleared. The bot did not change the role or nickname; make sure you reviewed them manually.' if n else 'No tracked automation issue for this member.',ephemeral=True)

    @app_commands.command(name='decision-channel',description='Set the staff-visible LOA board for accepted/denied decisions (Manager+)')
    async def decision_channel_command(self,interaction:discord.Interaction,channel:discord.TextChannel):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not await staff_channel_safe(interaction.guild,channel,cfg): return await interaction.followup.send('That channel cannot be used as the staff LOA board. @everyone must not be able to view it, all current staff must be able to view it, at least one configured staff role must have access, Server Members intent must be available, and the bot needs View Channel, Send Messages and Embed Links.',ephemeral=True)
        await self.bot.db.execute('INSERT INTO loa_decision_settings(guild_id,channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id',(str(interaction.guild.id),str(channel.id)))
        await interaction.followup.send('Staff LOA board configured. Accepted LOAs and other decisions will be posted there so all staff can see who is on LOA. The private reason is not included.',ephemeral=True)

    @app_commands.command(name='end',description='End a member’s current LOA early (Manager+)')
    @app_commands.rename(member='user')
    @app_commands.describe(member='Member whose active LOA should end',comment='Optional note shown to the member and reviewers')
    async def end(self,interaction:discord.Interaction,member:discord.Member,comment:str=''):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        if len(comment)>1000: return await interaction.response.send_message('Comment must be 1000 characters or fewer.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        gid=str(interaction.guild.id);uid=str(member.id);today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        effects=getattr(self.bot,'get_cog',lambda _:None)('LOAEffects')
        # Serialize the status transition against in-flight nickname/role reconciliation.
        async with (effects._lock if effects is not None else _no_lock()):
            rows=await self.bot.db.fetchall("SELECT id FROM loa_applications WHERE guild_id=? AND user_id=? AND "+ENDABLE_SQL+" ORDER BY id",(gid,uid,today,today))
            ids=[]
            for row in rows:
                changed=await self.bot.db.execute_changed("UPDATE loa_applications SET status='ended',end_cause='early',ended_at=?,end_notice_sent_at=NULL,ended_by=?,end_comment=? WHERE guild_id=? AND id=? AND "+ENDABLE_SQL,(now_iso(),str(interaction.user.id),comment.strip(),gid,row['id'],today,today))
                if changed:ids.append(row['id'])
        if not ids: return await interaction.followup.send('No active LOA or pending extension was found for this member in this server. A pending application or upcoming approved LOA is not active; check /loa records or /loa status.',ephemeral=True)
        try:lists_refreshed=await self.refresh_public_lists(gid)
        except Exception:
            lists_refreshed=False
            log.exception('Could not refresh public LOA lists after end')
        cleanup_failed=False
        if effects is not None:
            try: await effects.reconcile()
            except Exception:
                cleanup_failed=True
                log.exception('Immediate LOA cleanup after /loa end failed; queued notice will retry')
        ok=await self.notify(interaction.guild,uid,f'Your LOA was ended early by a manager. Application(s): {", ".join("#"+str(x) for x in ids)}. '+(f'Comment: {comment.strip()}' if comment.strip() else ''))
        pending=await self.bot.db.fetchone("SELECT 1 FROM loa_applications WHERE id IN ("+','.join('?' for _ in ids)+") AND end_notice_sent_at IS NULL LIMIT 1",tuple(ids))
        effect=await self.bot.db.fetchone('SELECT role_state,nick_state,last_error FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        pending_effect=await self.bot.db.fetchone('SELECT role_state,last_error FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        details=[f'Ended {len(ids)} active LOA(s) for <@{uid}>: {", ".join("#"+str(x) for x in ids)}. Status is now **🏁 Ended**.']
        details.append('End notice queued for the staff LOA board; it will retry when available.' if pending else 'End notice posted to the staff LOA board.')
        details.append('Member notified by DM.' if ok else 'DM could not be delivered.')
        if not lists_refreshed:details.append('One or more public LOA lists could not be refreshed; the bot will retry.')
        if effects is None or cleanup_failed:
            details.append('Role cleanup: not verified. Nickname cleanup: not verified; check /loa automation and logs.')
        else:
            role_pending=bool((effect and effect['role_state'] not in ('done','new')) or pending_effect)
            nick_pending=bool(effect and effect['nick_state'] not in ('done','new'))
            details.append('Role cleanup: pending or failed; check /loa automation.' if role_pending else 'Role cleanup: no tracked removal outstanding.')
            details.append('Nickname cleanup: pending or failed; check /loa automation.' if nick_pending else 'Nickname cleanup: no tracked restoration outstanding.')
            if (effect and effect['last_error']) or (pending_effect and pending_effect['last_error']):details.append('Discord cleanup encountered an error; automation will retry.')
        await interaction.followup.send(' '.join(details),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='review-channel',description='Set the private LOA review channel (Manager+)')
    async def review_channel(self,interaction:discord.Interaction,channel:discord.TextChannel):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not await channel_safe(interaction.guild,channel,cfg): return await interaction.followup.send('Channel is not verifiably private to Manager+, administrators, and the bot. Check channel overwrites, Server Members intent, and the bot’s View Channel, Send Messages and Embed Links permissions.',ephemeral=True)
        await self.bot.db.execute('INSERT INTO loa_settings(guild_id,channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id',(str(interaction.guild.id),str(channel.id)))
        await interaction.followup.send('Private LOA review channel configured. Its permissions are rechecked before each delivery.',ephemeral=True)
    @app_commands.command(name='apply',description='Open a private LOA application form')
    async def apply(self,interaction:discord.Interaction):
        if not interaction.guild or interaction.user.bot: return await interaction.response.send_message('Server members only.',ephemeral=True)
        if not await can_apply(interaction,self.bot.db): return await interaction.response.send_message('Staff only.',ephemeral=True)
        await interaction.response.send_modal(LOAApplicationModal(self))
    async def preview_application(self,interaction,start,end,reason):
        if not await can_apply(interaction,self.bot.db): return await interaction.response.send_message('Staff only.',ephemeral=True)
        a,b=parse_date(start),parse_date(end)
        if not a or not b: return await interaction.response.send_message('Enter valid dates as YYYY-MM-DD or DD/MM/YYYY.',ephemeral=True)
        if b<a: return await interaction.response.send_message(f'The end date ({b.isoformat()}) is before the start date ({a.isoformat()}).',ephemeral=True)
        reason=reason.strip()
        if not reason or len(reason)>1000: return await interaction.response.send_message('Provide a reason of 1–1000 characters.',ephemeral=True)
        embed=discord.Embed(title='Review your private LOA application',description=f'Start: **{a.isoformat()}**\nEnd: **{b.isoformat()}**\n\nConfirm to submit, or cancel. The reason is not displayed here.',color=discord.Color.blurple())
        await interaction.response.send_message(embed=embed,view=LOAPreview(self,interaction.user.id,a.isoformat(),b.isoformat(),reason),ephemeral=True)

    async def submit_application(self,interaction,start,end,reason):
        if not interaction.guild or interaction.user.bot: return await interaction.response.send_message('Server members only.',ephemeral=True)
        if not await can_apply(interaction,self.bot.db): return await interaction.response.send_message('Staff only.',ephemeral=True)
        a,b=parse_date(start),parse_date(end);reason=reason.strip()
        if not a or not b: return await interaction.response.send_message('Enter valid dates as YYYY-MM-DD or DD/MM/YYYY, for example 2027-01-05 or 05/01/2027.',ephemeral=True)
        if b<a: return await interaction.response.send_message(f'The end date ({b.isoformat()}) is before the start date ({a.isoformat()}). Check the day and month and try again.',ephemeral=True)
        if not reason or len(reason)>1000: return await interaction.response.send_message('Provide a reason of 1–1000 characters.',ephemeral=True)
        start,end=a.isoformat(),b.isoformat()
        await interaction.response.defer(ephemeral=True,thinking=True)
        if not await self.cfg_channel(interaction.guild): return await interaction.followup.send('A private LOA review channel must be configured before applying.',ephemeral=True)
        rid=await self.bot.db.insert_loa_if_available(interaction.guild.id,interaction.user.id,start,end,reason)
        if rid is None:
            existing=await self.bot.db.fetchone('SELECT id,status,start_date,end_date FROM loa_applications WHERE guild_id=? AND user_id=? AND '+OPEN_SQL+' ORDER BY id DESC LIMIT 1',(str(interaction.guild.id),str(interaction.user.id)))
            if existing:
                return await interaction.followup.send(f"You already have an open LOA record #{existing['id']}: {status_label(existing['status'])}, {existing['start_date']} to {existing['end_date']} (UTC). Pending or upcoming records also block another application; use /loa status.",ephemeral=True)
            return await interaction.followup.send('Another LOA request was submitted at the same time. Check /loa status and try again.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(rid,))
        delivered=await self.send_review(interaction.guild,row)
        await interaction.followup.send(f'Application #{rid} submitted.'+(' Review notification delivered.' if delivered else ' Review notification is queued; the bot will retry when its private review channel is available.'),ephemeral=True)
    @app_commands.command(name='status',description='View your current LOA applications privately')
    async def status(self,interaction:discord.Interaction):
        if not interaction.guild: return await interaction.response.send_message('Server only.',ephemeral=True)
        today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        rows=await self.bot.db.fetchall("SELECT * FROM loa_applications WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 10",(str(interaction.guild.id),str(interaction.user.id)))
        text='\n'.join(f"#{r['id']} · {status_label(r['status'])} · {r['start_date']} to {r['end_date']}" for r in rows) or 'No applications.'
        await interaction.response.send_message(embed=discord.Embed(title='Your LOA status',description=text),ephemeral=True)
    @app_commands.command(name='history',description='View your LOA history; Manager+ may inspect another member')
    async def history(self,interaction:discord.Interaction,member:discord.Member=None):
        if not interaction.guild: return await interaction.response.send_message('Server only.',ephemeral=True)
        target=member or interaction.user
        if target.id != interaction.user.id and not await manager(interaction,self.bot.db): return await interaction.response.send_message('Only Manager+ can view another member’s LOA history.',ephemeral=True)
        rows=await self.bot.db.fetchall('SELECT * FROM loa_applications WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 20',(str(interaction.guild.id),str(target.id)))
        text='\n'.join(f"#{r['id']} · {status_label(r['status'])} · {r['start_date']} to {r['end_date']}" for r in rows) or 'No applications.'
        await interaction.response.send_message(embed=discord.Embed(title='LOA history',description=text),ephemeral=True)
    async def active_list_embed(self,guild_id,page=0):
        today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        rows=await self.bot.db.fetchall("SELECT id,user_id,start_date,end_date,status FROM loa_applications WHERE guild_id=? AND "+ACTIVE_SQL+" ORDER BY start_date,id",(str(guild_id),today,today))
        # Defensively deduplicate any legacy anomalies without revealing reasons.
        unique={}
        for row in rows:unique[str(row['user_id'])]=row
        rows=list(unique.values());size=10;total=max(1,(len(rows)+size-1)//size);page=max(0,min(page,total-1))
        entries=[]
        for row in rows[page*size:(page+1)*size]:
            date=parse_date(row['end_date'])
            try:returned=(date+datetime.timedelta(days=1)).isoformat() if date else 'Unknown'
            except OverflowError:returned='After '+row['end_date']
            entries.append(f"<@{row['user_id']}> · Start: **{row['start_date']}** · Expected return: **{returned}** · {status_label(row['status'])}")
        embed=discord.Embed(title='Active Leaves of Absence',description='\n'.join(entries) or 'There are no active LOAs.',color=discord.Color.blurple())
        embed.set_footer(text=f'Page {page+1}/{total} · Dates UTC · Reasons are private')
        return embed,page,total

    async def restore_public_list_views(self):
        add_view=getattr(self.bot,'add_view',None)
        if add_view is None:return
        for row in await self.bot.db.fetchall('SELECT * FROM loa_public_lists'):
            try:
                _,page,total=await self.active_list_embed(row['guild_id'],row['page'])
                if total>1:
                    view=ActiveLOAListView(self,int(row['guild_id']),page)
                    view.previous.disabled=page<=0;view.next.disabled=page>=total-1
                    add_view(view,message_id=int(row['message_id']))
            except (ValueError,TypeError):log.warning('Invalid tracked public LOA list ID')

    @staticmethod
    def list_hash(embed):
        import hashlib,json
        return hashlib.sha256(json.dumps(embed.to_dict(),sort_keys=True).encode()).hexdigest()

    async def refresh_public_lists(self,guild_id=None,force=False):
        """Refresh tracked public lists after changes, including after restart.

        Discord failures leave the row in place for the next retry. Missing
        messages are pruned. Returns False if a refresh could not be verified.
        """
        ok=True
        async with self._list_lock:
            if guild_id is None: rows=await self.bot.db.fetchall('SELECT * FROM loa_public_lists')
            else: rows=await self.bot.db.fetchall('SELECT * FROM loa_public_lists WHERE guild_id=?',(str(guild_id),))
            for row in rows:
                embed,page,total=await self.active_list_embed(row['guild_id'],row['page'])
                digest=self.list_hash(embed)
                if not force and digest==row['content_hash']:continue
                guild=getattr(self.bot,'get_guild',lambda _:None)(int(row['guild_id']))
                if guild is None:ok=False;continue
                try:
                    channel=guild.get_channel(int(row['channel_id']))
                    if channel is None:channel=await guild.fetch_channel(int(row['channel_id']))
                    message=await channel.fetch_message(int(row['message_id']))
                    view=ActiveLOAListView(self,int(row['guild_id']),page) if total>1 else None
                    if view:view.previous.disabled=page<=0;view.next.disabled=page>=total-1
                    await message.edit(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
                    await self.bot.db.execute_changed('UPDATE loa_public_lists SET page=?,content_hash=? WHERE message_id=?',(page,digest,row['message_id']))
                except discord.NotFound:
                    await self.bot.db.execute_changed('DELETE FROM loa_public_lists WHERE message_id=?',(row['message_id'],))
                except (discord.HTTPException,AttributeError,TypeError,ValueError):
                    ok=False;log.warning('Could not refresh public LOA list; will retry',exc_info=True)
        return ok

    @app_commands.command(name='list',description='Post the currently active LOAs publicly (Manager+)')
    async def list(self,interaction:discord.Interaction):
        if not await manager(interaction,self.bot.db):return await interaction.response.send_message('Manager+ or Discord administrator only.',ephemeral=True)
        embed,page,total=await self.active_list_embed(interaction.guild.id)
        view=ActiveLOAListView(self,interaction.guild.id,page) if total>1 else None
        if view:view.previous.disabled=True
        await interaction.response.send_message(embed=embed,view=view,ephemeral=False,allowed_mentions=discord.AllowedMentions.none())
        try:
            message=await interaction.original_response()
            await self.bot.db.execute('INSERT OR REPLACE INTO loa_public_lists(guild_id,channel_id,message_id,page,content_hash) VALUES(?,?,?,?,?)',(str(interaction.guild.id),str(message.channel.id),str(message.id),page,self.list_hash(embed)))
        except Exception:
            log.exception('Could not register public LOA list for refresh')
            await interaction.followup.send('The list was posted, but automatic updates could not be registered. Run /loa list again for fresh data.',ephemeral=True)

    @app_commands.command(name='records',description='View LOA applications and filters privately (Manager+)')
    @app_commands.choices(filter=[app_commands.Choice(name='Recent',value='recent'),app_commands.Choice(name='Pending',value='pending'),app_commands.Choice(name='Active',value='active'),app_commands.Choice(name='Upcoming',value='upcoming')])
    async def records(self,interaction:discord.Interaction,filter:app_commands.Choice[str]=None):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        selected=filter.value if filter else 'recent'
        if selected not in ('recent','pending','active','upcoming'): return await interaction.response.send_message('Invalid filter.',ephemeral=True)
        gid=str(interaction.guild.id);today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        if selected=='pending':
            rows=await self.bot.db.fetchall("SELECT * FROM loa_applications WHERE guild_id=? AND status IN ('pending','extension_requested','cancellation_requested') ORDER BY id DESC LIMIT 25",(gid,))
        elif selected=='active':
            rows=await self.bot.db.fetchall("SELECT * FROM loa_applications WHERE guild_id=? AND "+ACTIVE_SQL+" ORDER BY start_date LIMIT 25",(gid,today,today))
        elif selected=='upcoming':
            rows=await self.bot.db.fetchall("SELECT * FROM loa_applications WHERE guild_id=? AND status IN ('approved','extension_requested','cancellation_requested') AND start_date>? ORDER BY start_date LIMIT 25",(gid,today))
        else:
            rows=await self.bot.db.fetchall('SELECT * FROM loa_applications WHERE guild_id=? ORDER BY id DESC LIMIT 25',(gid,))
        text='\n'.join(f"#{r['id']} · <@{r['user_id']}> · {status_label(r['status'])} · {r['start_date']} to {r['end_date']}" for r in rows) or 'No applications.'
        e=discord.Embed(title=f'{selected.title()} LOA applications',description=text)
        e.set_footer(text='Showing up to 25; active/upcoming dates use UTC.')
        await interaction.response.send_message(embed=e,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='overlaps',description='Privately find dates with overlapping approved LOAs (Manager+)')
    async def overlaps(self,interaction:discord.Interaction,days:app_commands.Range[int,1,365]=30):
        if not await manager(interaction,self.bot.db):
            return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        if not isinstance(days,int) or not 1<=days<=365:
            return await interaction.response.send_message('Choose a coverage window from 1 to 365 days.',ephemeral=True)
        today=datetime.datetime.now(datetime.timezone.utc).date()
        through=today+datetime.timedelta(days=days)
        rows=await self.bot.db.fetchall("""SELECT id,start_date,end_date FROM loa_applications
            WHERE guild_id=? AND reviewed_at IS NOT NULL
            AND status IN ('approved','extension_requested','cancellation_requested')
            AND start_date<=? AND end_date>=? ORDER BY start_date,end_date,id LIMIT 501""",
            (str(interaction.guild.id),through.isoformat(),today.isoformat()))
        coverage={}
        for row in rows[:500]:
            try:
                start=datetime.date.fromisoformat(str(row['start_date']))
                end=datetime.date.fromisoformat(str(row['end_date']))
            except (TypeError,ValueError):
                continue
            start=max(start,today);end=min(end,through)
            if start>end:continue
            current=start
            while current<=end:
                coverage.setdefault(current,set()).add(int(row['id']))
                current+=datetime.timedelta(days=1)
        intervals=[]
        for day in sorted(coverage):
            ids=tuple(sorted(coverage[day]))
            if len(ids)<2:continue
            if intervals and intervals[-1][1]+datetime.timedelta(days=1)==day and intervals[-1][2]==ids:
                intervals[-1]=(intervals[-1][0],day,ids)
            else:intervals.append((day,day,ids))
        lines=[]
        for start,end,ids in intervals[:20]:
            dates=start.isoformat() if start==end else f'{start.isoformat()} to {end.isoformat()}'
            shown=', '.join(f'#{item}' for item in ids[:12])
            if len(ids)>12:shown+=f' and {len(ids)-12} more'
            lines.append(f'**{dates}** · {len(ids)} concurrent approved LOAs · {shown}')
        description='\n'.join(lines) or f'No overlapping approved LOAs were found in the next {days} days.'
        if len(description)>3900:
            description=description[:3890]
            if '\n' in description:description=description.rsplit('\n',1)[0]
            description=description.rstrip()+'…'
        embed=discord.Embed(title='LOA coverage overlaps',description=description,color=0x5865f2)
        note='Only reviewed approved/extension/cancellation records are counted; pending applications and private reasons are omitted.'
        if len(rows)>500:note='Showing the first 500 matching applications. '+note
        if len(intervals)>20:note='Showing the first 20 overlap periods. '+note
        embed.set_footer(text=note)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='view',description='View an application (own or Manager+)')
    async def view(self,interaction:discord.Interaction,application_id:int):
        if not interaction.guild: return await interaction.response.send_message('Server only.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(interaction.guild.id),application_id))
        if row is None or (row['user_id'] != str(interaction.user.id) and not await manager(interaction,self.bot.db)): return await interaction.response.send_message('Application not found or access denied.',ephemeral=True)
        await interaction.response.send_message(embed=render(row),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='request',description='Request cancellation or an extension')
    @app_commands.choices(action=[app_commands.Choice(name='Cancel',value='cancel'),app_commands.Choice(name='Extend',value='extend')])
    async def request(self,interaction:discord.Interaction,application_id:int,action:app_commands.Choice[str]):
        if not interaction.guild or action.value not in ('cancel','extend'): return await interaction.response.send_message('Invalid request.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT status FROM loa_applications WHERE guild_id=? AND id=? AND user_id=?',(str(interaction.guild.id),application_id,str(interaction.user.id)))
        if not row or row['status']!='approved': return await interaction.response.send_message('No approved application found for your account.',ephemeral=True)
        await interaction.response.send_modal(LOARequestModal(self,application_id,action.value))
    async def submit_request(self,interaction,application_id,action,note):
        if not interaction.guild or action not in ('cancel','extend') or not note.strip() or len(note)>1000: return await interaction.response.send_message('Invalid request.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        status='cancellation_requested' if action=='cancel' else 'extension_requested'
        changed=await self.bot.db.execute_changed("UPDATE loa_applications SET status=?,request_note=?,review_channel_id=NULL,review_message_id=NULL WHERE guild_id=? AND id=? AND user_id=? AND status='approved'",(status,note.strip(),str(interaction.guild.id),application_id,str(interaction.user.id)))
        if not changed: return await interaction.followup.send('No approved application found for your account.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(interaction.guild.id),application_id))
        delivered=await self.send_review(interaction.guild,row)
        refreshed=await self.refresh_effects() if action=='extend' else False
        effect=await self.bot.db.fetchone('SELECT last_error FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(str(interaction.guild.id),str(interaction.user.id)))
        extra=(' Pending-extension automation needs attention; ask a manager to check /loa automation.' if effect and effect['last_error'] else '')
        await interaction.followup.send('Request recorded.'+(' Review notification delivered.' if delivered else ' Review notification is queued; the bot will retry when its private review channel is available.')+extra,ephemeral=True)
    @app_commands.command(name='review',description='Approve or deny an LOA application or request (Manager+)')
    @app_commands.choices(decision=[app_commands.Choice(name='Approve',value='approve'),app_commands.Choice(name='Deny',value='deny')])
    async def review(self,interaction:discord.Interaction,application_id:int,decision:app_commands.Choice[str]):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        if decision.value not in ('approve','deny'): return await interaction.response.send_message('Invalid decision.',ephemeral=True)
        await interaction.response.send_modal(LOAReviewModal(self,application_id,decision.value))
    async def submit_review(self,interaction,application_id,decision,comment):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        if decision not in ('approve','deny') or len(comment)>1000: return await interaction.response.send_message('Invalid decision.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(interaction.guild.id),application_id))
        if not row or row['status'] not in ('pending','cancellation_requested','extension_requested'): return await interaction.followup.send('No pending application or request found.',ephemeral=True)
        if row['status']=='extension_requested' and decision=='approve':
            return await interaction.followup.send('Extension approval requires a new end date; use /loa extend-review.',ephemeral=True)
        new=('approved' if decision=='approve' else 'denied') if row['status']=='pending' else ('cancelled' if row['status']=='cancellation_requested' and decision=='approve' else 'approved')
        today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        if row['status']=='extension_requested' and decision=='deny' and row['end_date']<today:new='ended'
        changed=await self.bot.db.execute_changed('UPDATE loa_applications SET status=?,reviewer_id=?,review_comment=?,reviewed_at=?,end_cause=?,ended_at=?,end_notice_sent_at=NULL WHERE guild_id=? AND id=? AND status=?',(new,str(interaction.user.id),comment,now_iso(),'extension_denied' if new=='ended' else None,now_iso() if new=='ended' else None,str(interaction.guild.id),application_id,row['status']))
        if not changed: return await interaction.followup.send('Application changed; check it and retry.',ephemeral=True)
        if new=='ended':
            refreshed=await self.refresh_effects()
            updated_row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE id=?',(application_id,))
            posted=bool(updated_row['end_notice_sent_at']);updated=await self.update_review_message(interaction.guild,updated_row)
        else:
            updated,posted,updated_row=await self.publish_decision(interaction.guild,application_id)
            refreshed=await self.refresh_effects()
        current=await self.bot.db.fetchone('SELECT status FROM loa_applications WHERE guild_id=? AND id=?',(str(interaction.guild.id),application_id))
        actual=current['status'] if current else new
        outcome=(f"{row['status'].replace('_',' ')} {'approved' if decision == 'approve' else 'denied'}; LOA status is {status_label(actual)}" if row['status']!='pending' else status_label(actual))
        ok=await self.notify(interaction.guild,row['user_id'],f'Application #{application_id}: {outcome}. '+(f'Comment: {comment}' if comment else ''))
        details=[f'Decision recorded: LOA #{application_id} is now **{status_label(actual)}**.']
        details.append('Review message updated.' if updated else 'Review message could not be updated; /loa status and /loa view show the recorded status.')
        details.append('Decision posted to the staff LOA board.' if posted else 'Decision queued for the staff LOA board; it will retry when available.')
        effect=await self.bot.db.fetchone('SELECT last_error FROM loa_effects WHERE guild_id=? AND user_id=?',(str(interaction.guild.id),row['user_id']))
        pending_effect=await self.bot.db.fetchone('SELECT last_error FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(str(interaction.guild.id),row['user_id']))
        if (effect and effect['last_error']) or (pending_effect and pending_effect['last_error']): details.append('LOA role/nickname automation needs attention; check /loa automation.')
        elif refreshed: details.append('LOA role/nickname automation refreshed.')
        details.append('Member notified by DM.' if ok else 'DM could not be delivered.')
        await interaction.followup.send(' '.join(details),ephemeral=True)
    @app_commands.command(name='extend-review',description='Approve an extension with a new end date (Manager+)')
    async def extend_review(self,interaction:discord.Interaction,application_id:int):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        await interaction.response.send_modal(LOAExtensionModal(self,application_id))
    async def submit_extension(self,interaction,application_id,new_end,comment):
        if not await manager(interaction,self.bot.db): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        date=parse_date(new_end)
        row=await self.bot.db.fetchone('SELECT * FROM loa_applications WHERE guild_id=? AND id=?',(str(interaction.guild.id),application_id))
        if not row or row['status']!='extension_requested' or not date or not parse_date(row['end_date']) or date<=parse_date(row['end_date']) or date<datetime.datetime.now(datetime.timezone.utc).date() or len(comment)>1000: return await interaction.response.send_message('Invalid request or date. Choose a valid new end date after the original end date and not before today (UTC).',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        new_end=date.isoformat()
        changed=await self.bot.db.execute_changed("UPDATE loa_applications SET status='approved',end_date=?,reviewer_id=?,review_comment=?,reviewed_at=? WHERE guild_id=? AND id=? AND status='extension_requested'",(new_end,str(interaction.user.id),comment,now_iso(),str(interaction.guild.id),application_id))
        if not changed: return await interaction.followup.send('Application changed; retry.',ephemeral=True)
        updated,posted,updated_row=await self.publish_decision(interaction.guild,application_id)
        refreshed=await self.refresh_effects()
        ok=await self.notify(interaction.guild,row['user_id'],f'Your LOA #{application_id} was extended to {new_end}. '+comment)
        details=[f"Extension recorded: LOA #{application_id} is now **{status_label('approved')}** until {new_end}."]
        details.append('Review message updated.' if updated else 'Review message could not be updated; /loa status and /loa view show the recorded status.')
        details.append('Decision posted to the staff LOA board.' if posted else 'Decision queued for the staff LOA board; it will retry when available.')
        effect=await self.bot.db.fetchone('SELECT last_error FROM loa_effects WHERE guild_id=? AND user_id=?',(str(interaction.guild.id),row['user_id']))
        pending_effect=await self.bot.db.fetchone('SELECT last_error FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(str(interaction.guild.id),row['user_id']))
        if (effect and effect['last_error']) or (pending_effect and pending_effect['last_error']): details.append('LOA automation needs attention; check /loa automation.')
        details.append('Member notified by DM.' if ok else 'DM could not be delivered.')
        await interaction.followup.send(' '.join(details),ephemeral=True)
