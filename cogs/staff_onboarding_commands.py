"""Manager configuration and controls for private staff onboarding."""
import asyncio
import json
import discord
from discord import app_commands
from core.database import now_epoch
from core.config_store import load_config
from core.staff_onboarding import private_thread_parent_safe,validate_template
from core.interaction_errors import SafeModal,SafeView
from cogs.private_strikes import is_manager,safe_review_channel
from cogs.tickets import sensitive_manager_roles


class PanelStyleModal(SafeModal):
    def __init__(self,bot,gid,row):
        super().__init__(title='Onboarding panel message')
        self.bot,self.gid=bot,str(gid)
        self.old_title,self.old_description=row['panel_title'],row['panel_description']
        self.title_input=discord.ui.TextInput(label='Embed title',default=self.old_title,max_length=256)
        self.description_input=discord.ui.TextInput(label='Embed message',style=discord.TextStyle.paragraph,default=self.old_description,max_length=4000)
        self.add_item(self.title_input);self.add_item(self.description_input)

    async def on_submit(self,interaction):
        if not interaction.guild or str(interaction.guild.id)!=self.gid or not await is_manager(interaction,self.bot.db):
            return await interaction.response.send_message('Only Manager+ can edit onboarding.',ephemeral=True)
        from core.onboarding_resources import utf16_length
        title,description=self.title_input.value,self.description_input.value
        if not title.strip() or not description.strip():return await interaction.response.send_message('A title and message are required.',ephemeral=True)
        if utf16_length(title)>256 or utf16_length(description)>4000:return await interaction.response.send_message('Use a title up to 256 characters and a message up to 4,000 characters.',ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        if not service:return await interaction.response.send_message('Onboarding is unavailable.',ephemeral=True)
        async with service.guild_locks.setdefault(self.gid,asyncio.Lock()):
            async with self.bot.db._lock:
                c=self.bot.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    changed=c.execute('UPDATE staff_onboarding_settings SET panel_title=?,panel_description=? WHERE guild_id=? AND panel_title=? AND panel_description=?',(title,description,self.gid,self.old_title,self.old_description)).rowcount
                    if changed:c.execute("INSERT INTO staff_onboarding_events(guild_id,actor_id,kind,created_at) VALUES(?,?,'panel_style_configured',?)",(self.gid,str(interaction.user.id),now_epoch()))
                    c.commit()
                except Exception:c.rollback();raise
        await interaction.response.send_message('Panel message saved for new panels; existing messages were not changed.' if changed else 'Settings changed while the editor was open. Reopen it and try again.',ephemeral=True)


class ResourceEditModal(SafeModal):
    def __init__(self,bot,guild_id,role_id,section,original):
        if section not in ('welcome','guide','rules','training','responsibilities','support'):raise ValueError('Invalid resource section')
        super().__init__(title='Edit '+section.title())
        self.bot,self.guild_id,self.role_id,self.section,self.original=bot,str(guild_id),str(role_id),section,original or ''
        from core.onboarding_resources import utf16_length,chunks_by_units
        if utf16_length(self.original)>20000:raise ValueError('This section exceeds the editor limit; no text was changed.')
        chunks=chunks_by_units(self.original,4000)
        if len(chunks)>5:raise ValueError('This section cannot fit safely in five editor parts; no text was changed.')
        self.parts=[]
        for i in range(5):
            field=discord.ui.TextInput(label=f'{section.title()} · part {i+1}/5',style=discord.TextStyle.paragraph,
                default=chunks[i] if i<len(chunks) else '',max_length=4000,required=False)
            self.parts.append(field);self.add_item(field)
        self.content=self.parts[0]

    async def on_submit(self,interaction):
        if not interaction.guild or str(interaction.guild.id)!=self.guild_id or not await is_manager(interaction,self.bot.db):
            return await interaction.response.send_message('Only Manager+ can edit these resources.',ephemeral=True)
        from core.onboarding_resources import utf16_length
        if any(utf16_length(part.value)>4000 for part in self.parts):return await interaction.response.send_message('Each editor part must be at most 4,000 characters.',ephemeral=True)
        value=''.join(part.value for part in self.parts)
        if utf16_length(value)>20000:return await interaction.response.send_message('This section exceeds 20,000 characters.',ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        if not service:return await interaction.response.send_message('Onboarding is unavailable.',ephemeral=True)
        conflict=False
        async with service.guild_locks.setdefault(self.guild_id,asyncio.Lock()):
            async with self.bot.db._lock:
                c=self.bot.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    row=c.execute('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(self.guild_id,self.role_id)).fetchone()
                    if not row or (row[self.section] or '')!=self.original:
                        c.rollback();conflict=True
                    else:
                        # section is restricted to a fixed list in the constructor.
                        c.execute(f'UPDATE staff_onboarding_roles SET {self.section}=? WHERE guild_id=? AND role_id=?',(value,self.guild_id,self.role_id))
                        c.execute("""UPDATE staff_onboarding_members SET resources_state='dirty',status=CASE WHEN status='completed' THEN 'accepted' ELSE status END,updated_at=?
                            WHERE guild_id=? AND role_id=? AND notebook_id IS NOT NULL AND resources_state='sent'""",(now_epoch(),self.guild_id,self.role_id))
                        c.execute("INSERT INTO staff_onboarding_events(guild_id,actor_id,role_id,kind,created_at) VALUES(?,?,?,'resources_configured',?)",(self.guild_id,str(interaction.user.id),self.role_id,now_epoch()))
                        c.commit()
                except Exception:c.rollback();raise
        await interaction.response.send_message('This section changed while the editor was open. Reopen it and try again.' if conflict else 'Saved. Existing notebook resource messages will be updated after privacy checks.',ephemeral=True)


class OptionalResourcesModal(SafeModal):
    def __init__(self,bot,guild_id,role_id,row):
        super().__init__(title='Optional onboarding resources')
        self.bot,self.guild_id,self.role_id=bot,str(guild_id),str(role_id)
        self.keys=('welcome','guide','rules','training')
        self.before={key:row[key] or '' for key in self.keys}
        self.inputs={}
        for key in self.keys:
            field=discord.ui.TextInput(label=key.title(),style=discord.TextStyle.paragraph,default=self.before[key],required=False,max_length=900)
            self.inputs[key]=field;self.add_item(field)

    async def on_submit(self,interaction):
        if not interaction.guild or str(interaction.guild.id)!=self.guild_id or not await is_manager(interaction,self.bot.db):
            return await interaction.response.send_message('Only Manager+ can edit these resources.',ephemeral=True)
        values=[self.inputs[key].value.strip() for key in self.keys]
        if any(len(value)>900 for value in values):return await interaction.response.send_message('Each optional section must be at most 900 characters.',ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        if not service:return await interaction.response.send_message('Onboarding is unavailable.',ephemeral=True)
        conflict=False
        async with service.guild_locks.setdefault(self.guild_id,asyncio.Lock()):
            async with self.bot.db._lock:
                c=self.bot.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    row=c.execute('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(self.guild_id,self.role_id)).fetchone()
                    if not row or any((row[key] or '')!=self.before[key] for key in self.keys):
                        c.rollback();conflict=True
                    else:
                        c.execute('UPDATE staff_onboarding_roles SET welcome=?,guide=?,rules=?,training=? WHERE guild_id=? AND role_id=?',(*values,self.guild_id,self.role_id))
                        c.execute("""UPDATE staff_onboarding_members SET resources_state='dirty',status=CASE WHEN status='completed' THEN 'accepted' ELSE status END,updated_at=?
                            WHERE guild_id=? AND role_id=? AND notebook_id IS NOT NULL AND resources_state='sent'""",(now_epoch(),self.guild_id,self.role_id))
                        c.execute("INSERT INTO staff_onboarding_events(guild_id,actor_id,role_id,kind,created_at) VALUES(?,?,?,'resources_configured',?)",(self.guild_id,str(interaction.user.id),self.role_id,now_epoch()))
                        c.commit()
                except Exception:c.rollback();raise
        await interaction.response.send_message('Resources changed while this form was open. Reopen it to avoid overwriting newer changes.' if conflict else 'Resources saved. Existing notebooks will be updated after privacy checks.',ephemeral=True)


def onboarding_preview_pages(role_name,role_row,tasks):
    from core.onboarding_resources import SECTIONS,chunks_by_units
    pages=[f"**Read-only onboarding preview · {role_name}**\nThis preview does not create messages, sessions, roles, or change saved data. Member flow: welcome and resources when configured → optional checklist → completion readiness."]
    for key,title in SECTIONS:
        text=role_row[key] or ''
        if not text.strip():text='(No content configured.)'
        parts=chunks_by_units(text,1700)
        for index,part in enumerate(parts,1):pages.append(f"**{title} · part {index}/{len(parts)}**\n{part}")
    checklist='\n'.join(f"{'Required' if task['required'] else 'Optional'} · {task['title']}" for task in tasks) or 'No checklist tasks configured.'
    checklist_parts=chunks_by_units(checklist,1700)
    for index,part in enumerate(checklist_parts,1):
        pages.append(f"**Checklist · part {index}/{len(checklist_parts)}**\n{part}\n\nRequired tasks gate completion; optional tasks do not.")
    return pages


class OnboardingPreviewView(SafeView):
    """Read-only, private walkthrough of the configured member journey."""
    def __init__(self,bot,guild_id,actor_id,pages):
        super().__init__(timeout=300)
        self.bot,self.guild_id,self.actor_id,self.pages=bot,str(guild_id),int(actor_id),list(pages)
        self.index=0
        self.previous.disabled=True
        self.next.disabled=len(self.pages)<=1

    async def interaction_check(self,interaction):
        if not await super().interaction_check(interaction):return False
        if interaction.user.id!=self.actor_id or not interaction.guild or str(interaction.guild.id)!=self.guild_id:
            await interaction.response.send_message('Only the manager who opened this preview can use it.',ephemeral=True)
            return False
        if not await is_manager(interaction,self.bot.db):
            await interaction.response.send_message('Only Manager+ can preview onboarding.',ephemeral=True)
            return False
        return True

    @discord.ui.button(label='Previous',style=discord.ButtonStyle.secondary,row=0)
    async def previous(self,interaction,button):
        self.index=max(0,self.index-1)
        self.previous.disabled=self.index==0
        self.next.disabled=self.index>=len(self.pages)-1
        await interaction.response.edit_message(content=self.pages[self.index],view=self,allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label='Next',style=discord.ButtonStyle.primary,row=0)
    async def next(self,interaction,button):
        self.index=min(len(self.pages)-1,self.index+1)
        self.previous.disabled=self.index==0
        self.next.disabled=self.index>=len(self.pages)-1
        await interaction.response.edit_message(content=self.pages[self.index],view=self,allowed_mentions=discord.AllowedMentions.none())


async def onboarding_readiness_report(bot,db,guild):
    """Shared operational readiness report for /onboarding and /config."""
    gid=str(guild.id);checks=[];blockers=[]
    settings=await db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
    roles=await db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=? ORDER BY role_id',(gid,))
    if not settings:
        blockers.append('Onboarding channels are not configured.')
    else:
        checks.append('Detection '+('enabled' if settings['enabled'] else 'disabled')+' · baseline '+('complete' if settings['baseline_ready'] else 'pending'))
        cfg=await load_config(db,gid)
        if settings['panel_mode'] not in ('private','shared'):blockers.append('Panel mode is invalid; choose private threads or shared channel panels.')
        if not bot.intents.members:blockers.append('Server Members intent is disabled in bot code; verify it is also enabled in the Developer Portal.')
        try:parent=guild.get_channel(int(settings['panel_channel_id'])) if settings['panel_channel_id'] else None
        except (ValueError,TypeError):parent=None
        if parent is None and settings['panel_channel_id']:
            try:parent=await guild.fetch_channel(int(settings['panel_channel_id']))
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):parent=None
        if not isinstance(parent,discord.TextChannel) or parent.guild.id!=guild.id:
            blockers.append('Panel parent is missing or is not a server text channel.')
        elif not guild.me:blockers.append('Bot member could not be verified.')
        else:
            perms=parent.permissions_for(guild.me)
            needed=('view_channel','send_messages','embed_links','send_messages_in_threads','create_private_threads','manage_threads') if settings['panel_mode']=='private' else ('view_channel','send_messages','embed_links','read_message_history')
            missing=[name for name in needed if not getattr(perms,name,False)]
            if missing:blockers.append('Panel parent missing permissions: '+', '.join(missing)+'.')
            else:checks.append(f"Panel parent and {settings['panel_mode']} mode permissions verified ({parent.name}).")
            managers=sensitive_manager_roles(guild,cfg)
            if not managers:
                blockers.append('No verified Manager+ role is available to access onboarding panels.')
            else:
                manager_permissions=('view_channel','manage_threads') if settings['panel_mode']=='private' else ('view_channel',)
                for manager_role in managers:
                    role_perms=parent.permissions_for(manager_role)
                    role_missing=[name for name in manager_permissions if not getattr(role_perms,name,False)]
                    if role_missing:
                        blockers.append(f"Manager role {manager_role.name} cannot access onboarding panels; missing: {', '.join(role_missing)}.")
                if settings['panel_mode']=='private' and not private_thread_parent_safe(guild,parent,managers):
                    blockers.append('Private panel access cannot be verified safely: ensure the member cache is complete and only Manager+ can use Manage Threads on the parent.')
        try:audit=guild.get_channel(int(settings['audit_channel_id'])) if settings['audit_channel_id'] else None
        except (ValueError,TypeError):audit=None
        if audit is None and settings['audit_channel_id']:
            try:audit=await guild.fetch_channel(int(settings['audit_channel_id']))
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):audit=None
        if not audit or not await safe_review_channel(guild,audit,await load_config(db,gid)):
            blockers.append('Audit destination is missing or not verifiably private to managers.')
        else:checks.append('Manager-only audit destination verified.')
    for config in roles:
        try:role=guild.get_role(int(config['role_id']))
        except (ValueError,TypeError):role=None
        try:cat=guild.get_channel(int(config['notebook_category_id']))
        except (ValueError,TypeError):cat=None
        if role is None:blockers.append(f"Trigger role {config['role_id']} no longer exists.")
        if not isinstance(cat,discord.CategoryChannel) or cat.guild.id!=guild.id:blockers.append(f"Notebook category for role {config['role_id']} is missing or invalid.")
        elif guild.me and not all(getattr(cat.permissions_for(guild.me),p,False) for p in ('view_channel','manage_channels')):blockers.append(f"Bot lacks View Channel or Manage Channels in notebook category {cat.name}.")
        try:completion_ids=json.loads(config['completion_role_ids'] or '[]')
        except (TypeError,ValueError):completion_ids=[];blockers.append(f"Role {config['role_id']} has invalid completion-role configuration.")
        if not isinstance(completion_ids,list):completion_ids=[];blockers.append(f"Role {config['role_id']} has invalid completion-role configuration.")
        for rid in completion_ids:
            completion=guild.get_role(int(rid)) if str(rid).isdigit() else None
            if completion is None or completion.managed or not guild.me or completion>=guild.me.top_role:
                blockers.append(f"Completion role {rid} for trigger {config['role_id']} is missing or not assignable by the bot.")
        if role and isinstance(cat,discord.CategoryChannel):checks.append(f"Role {role.name}: trigger role and notebook category configured; resource content is optional.")
    if not roles:blockers.append('No onboarding trigger roles are configured.')
    counts=await db.fetchall("SELECT status,COUNT(*) AS n FROM staff_onboarding_members WHERE guild_id=? GROUP BY status",(gid,))
    uncertain=await db.fetchone("""SELECT COUNT(*) AS n FROM staff_onboarding_members WHERE guild_id=? AND
        (thread_state='uncertain' OR panel_state='uncertain' OR notebook_state='uncertain' OR resources_state='uncertain')""",(gid,))
    pending_roles=await db.fetchone("SELECT COUNT(*) AS n FROM staff_onboarding_completion_role_intents WHERE guild_id=? AND state IN ('pending','failed','uncertain','applying')",(gid,))
    checks.append('Sessions: '+(', '.join(f"{r['status']} {r['n']}" for r in counts) or 'none')+f" · unresolved delivery: {uncertain['n']} · completion roles needing review: {pending_roles['n']}")
    if uncertain['n']:blockers.append(f"{uncertain['n']} onboarding delivery operation(s) need manager review.")
    if pending_roles['n']:blockers.append(f"{pending_roles['n']} completion-role assignment(s) are pending or need attention.")
    label='NOT CONFIGURED' if not settings or not roles else 'NEEDS ATTENTION' if blockers or not settings['enabled'] or not settings['baseline_ready'] else 'READY'
    return label,checks,blockers


class StaffOnboardingGroup(app_commands.Group):
    def __init__(self,bot,*,name='staff-onboarding'):
        super().__init__(name=name,description='Configure and manage staff onboarding')
        self.bot,self.db=bot,bot.db

    @app_commands.command(name='menu',description='Open the staff onboarding configuration menu')
    async def menu(self,interaction:discord.Interaction):
        from cogs.onboarding_config_ui import open_menu
        await open_menu(self.bot,interaction)

    @app_commands.command(name='preview',description='Preview the member onboarding journey without changing server data')
    async def preview(self,interaction:discord.Interaction,role:discord.Role):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ can preview onboarding.',ephemeral=True)
        if not interaction.guild or role.guild.id!=interaction.guild.id:
            return await interaction.response.send_message('Choose a role in this server.',ephemeral=True)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(str(interaction.guild.id),str(role.id)))
        if not row:return await interaction.response.send_message('Configure this trigger role first with /onboarding role.',ephemeral=True)
        tasks=await self.db.fetchall('SELECT title,required FROM onboarding_checklist_tasks WHERE guild_id=? AND role_id=? AND active=1 ORDER BY id',(str(interaction.guild.id),str(role.id)))
        pages=onboarding_preview_pages(role.name,row,tasks)
        view=OnboardingPreviewView(self.bot,interaction.guild.id,interaction.user.id,pages)
        await interaction.response.send_message(pages[0],view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='configure',description='Set onboarding, private audit and welcome channels')
    @app_commands.describe(panel_channel='Onboarding panel channel (default) or private-thread parent',audit_channel='Manager-only audit channel',announcement_channel='Optional new-staff welcome channel',announce='Announce new staff when enabled',archive_on_remove='Remove notebook access when staff roles are removed',shared_panel='Use channel panels (default); set false to use private threads')
    async def configure(self,interaction:discord.Interaction,panel_channel:discord.TextChannel,audit_channel:discord.TextChannel,announcement_channel:discord.TextChannel=None,announce:bool=False,archive_on_remove:bool=True,shared_panel:bool=None):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True)
        guild=interaction.guild;gid=str(guild.id)
        if any(ch.guild.id!=guild.id for ch in [panel_channel,audit_channel]+([announcement_channel] if announcement_channel else [])):
            return await interaction.response.send_message('All channels must belong to this server.',ephemeral=True)
        if announce and not announcement_channel:return await interaction.response.send_message('Choose an announcement channel or turn announcements off.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        cfg=await load_config(self.db,gid)
        if not await safe_review_channel(guild,audit_channel,cfg):return await interaction.followup.send('Cannot verify the audit channel is manager-only. Administrators bypass channel restrictions.',ephemeral=True)
        old_settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
        mode=('shared' if shared_panel else 'private') if shared_panel is not None else (old_settings['panel_mode'] if old_settings else 'shared')
        mine=panel_channel.permissions_for(guild.me) if guild.me else None
        required=('view_channel','send_messages','embed_links','read_message_history') if mode=='shared' else ('view_channel','send_messages','embed_links','send_messages_in_threads','create_private_threads','manage_threads')
        if not mine or not all(getattr(mine,p,False) for p in required):
            return await interaction.followup.send('The bot is missing required permissions for the selected panel mode: '+', '.join(required)+'.',ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        async with service.guild_locks.setdefault(gid,asyncio.Lock()):
            old=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
            if (old is None)!=(old_settings is None) or (old and old_settings and any(old[k]!=old_settings[k] for k in ('panel_mode','panel_channel_id','audit_channel_id','announcement_channel_id','announcements_enabled','archive_on_remove'))):
                return await interaction.followup.send('Onboarding settings changed while you were configuring them. Review and try again.',ephemeral=True)
            if old and old['panel_channel_id'] and old['panel_channel_id']!=str(panel_channel.id):
                existing=await self.db.fetchone('SELECT 1 FROM staff_onboarding_members WHERE guild_id=? AND thread_id IS NOT NULL LIMIT 1',(gid,))
                if existing:return await interaction.followup.send('Existing private onboarding threads use the current parent. Move/recover them through a migration before changing it.',ephemeral=True)
            await self.db.execute("""INSERT INTO staff_onboarding_settings(guild_id,panel_channel_id,announcement_channel_id,audit_channel_id,announcements_enabled,archive_on_remove,panel_mode)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(guild_id) DO UPDATE SET panel_channel_id=excluded.panel_channel_id,
                announcement_channel_id=excluded.announcement_channel_id,audit_channel_id=excluded.audit_channel_id,
                announcements_enabled=excluded.announcements_enabled,archive_on_remove=excluded.archive_on_remove,panel_mode=excluded.panel_mode""",
                (gid,str(panel_channel.id),str(announcement_channel.id) if announcement_channel else None,str(audit_channel.id),int(announce),int(archive_on_remove),mode))
            if mode=='shared' and old and old['panel_mode']!='shared':
                # Inventory existing role holders silently before tracking new role grants.
                await self.db.execute_changed('UPDATE staff_onboarding_settings SET baseline_ready=0 WHERE guild_id=?',(gid,))
            new_announcement=str(announcement_channel.id) if announcement_channel else None
            if not announce or (old and old['announcement_channel_id']!=new_announcement):
                await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='cancelled' WHERE guild_id=? AND kind='welcome' AND delivery='pending'",(gid,))
            if old and old['audit_channel_id']!=str(audit_channel.id):
                await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='cancelled' WHERE guild_id=? AND kind!='welcome' AND delivery='pending'",(gid,))
            await service.event(gid,'settings_changed',actor_id=interaction.user.id)
        message='Shared personal panels are visible to everyone who can view the channel; only the targeted member can answer. Notebooks and audit remain private.' if mode=='shared' else 'Staff must see the parent; Manager+ need Manage Threads. Non-manager Manage Threads access can expose private threads, so onboarding pauses if detected.'
        await interaction.followup.send('Channels saved. '+message+' Discord administrators bypass restrictions. Configure each trigger role and notebook category, then enable detection. Resource content is optional.',ephemeral=True)

    @app_commands.command(name='panel-style',description='Customize the onboarding panel title and message')
    async def panel_style(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(str(interaction.guild.id),))
        if not row:return await interaction.response.send_message('Configure the onboarding channels first.',ephemeral=True)
        await interaction.response.send_modal(PanelStyleModal(self.bot,interaction.guild.id,row))

    @app_commands.command(name='role',description='Configure a staff role and private notebook layout')
    @app_commands.describe(role='Staff role to detect',category='Notebook category',emoji='Optional role emoji (the default notebook name uses 📗)',senior_role='Optional role allowed to view notebooks',name_template='Default: 【📗】{username}-notebook. Use {emoji}, {username}, {user_id}, {role}')
    async def role(self,interaction:discord.Interaction,role:discord.Role,category:discord.CategoryChannel,emoji:str='📗',senior_role:discord.Role=None,name_template:str='【📗】{username}-notebook'):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True)
        guild=interaction.guild;gid=str(guild.id)
        if role.guild.id!=guild.id or category.guild.id!=guild.id or role.id==guild.default_role.id or (senior_role and (senior_role.guild.id!=guild.id or senior_role.id==guild.default_role.id)):
            return await interaction.response.send_message('Use roles and a category from this server; @everyone is not allowed.',ephemeral=True)
        emoji=emoji.strip()
        if len(emoji)>32 or any(ord(c)<32 for c in emoji):return await interaction.response.send_message('Use a Unicode emoji of up to 32 characters.',ephemeral=True)
        try:validate_template(name_template)
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        async with service.guild_locks.setdefault(gid,asyncio.Lock()):
            old=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,str(role.id)))
            await self.db.execute("""INSERT INTO staff_onboarding_roles(guild_id,role_id,emoji,notebook_category_id,notebook_template,senior_role_id)
                VALUES(?,?,?,?,?,?) ON CONFLICT(guild_id,role_id) DO UPDATE SET emoji=excluded.emoji,
                notebook_category_id=excluded.notebook_category_id,notebook_template=excluded.notebook_template,senior_role_id=excluded.senior_role_id""",
                (gid,str(role.id),emoji,str(category.id),name_template,str(senior_role.id) if senior_role else None))
            if not old:
                # Never mass-announce all existing holders of a newly configured role.
                await self.db.execute_changed('UPDATE staff_onboarding_settings SET baseline_ready=0 WHERE guild_id=?',(gid,))
            else:
                await self.db.execute_changed("UPDATE staff_onboarding_members SET notebook_state='dirty',status=CASE WHEN status='completed' THEN 'accepted' ELSE status END,updated_at=? WHERE guild_id=? AND role_id=? AND notebook_id IS NOT NULL AND notebook_state='ready'",(now_epoch(),gid,str(role.id)))
            await service.event(gid,'role_configured',actor_id=interaction.user.id,role_id=role.id)
        await interaction.response.send_message('Role configuration saved. The selected senior role can view notebooks; Discord administrators always bypass restrictions. Newly added roles are baselined without mass announcements.',ephemeral=True)

    @app_commands.command(name='completion-roles',description='Configure roles granted after onboarding requirements are complete')
    @app_commands.describe(onboarding_role='Configured staff role this completion rule belongs to',role='Role granted after completion',role_2='Additional completion role',role_3='Additional completion role',clear='Remove all configured completion roles')
    async def completion_roles(self,interaction:discord.Interaction,onboarding_role:discord.Role,role:discord.Role=None,role_2:discord.Role=None,role_3:discord.Role=None,clear:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True)
        if not interaction.guild or onboarding_role.guild.id!=interaction.guild.id:
            return await interaction.response.send_message('Choose an onboarding role from this server.',ephemeral=True)
        if clear and any(x is not None for x in (role,role_2,role_3)):
            return await interaction.response.send_message('Choose completion roles or clear them, not both.',ephemeral=True)
        selected=[x for x in (role,role_2,role_3) if x is not None]
        if not clear and not selected:return await interaction.response.send_message('Choose at least one role, or set clear:true.',ephemeral=True)
        guild=interaction.guild
        if guild.me is None or not guild.me.guild_permissions.manage_roles:
            return await interaction.response.send_message('The bot needs Manage Roles before completion roles can be configured.',ephemeral=True)
        for item in selected:
            if item.guild.id!=guild.id or item.is_default() or item.managed or item>=guild.me.top_role:
                return await interaction.response.send_message(f'{item.mention} is not a valid assignable role for this server and bot hierarchy.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        from core.onboarding_completion import set_completion_roles
        changed=await set_completion_roles(self.db,guild.id,onboarding_role.id,[r.id for r in selected] if not clear else [])
        if not changed:
            return await interaction.response.send_message('That role is not configured as an onboarding trigger. Configure it with /onboarding role first.',ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        await service.event(guild.id,'completion_roles_configured',actor_id=interaction.user.id,role_id=onboarding_role.id,detail=','.join(str(r.id) for r in selected))
        if selected:
            await service.process_completion_roles(guild)
        await interaction.response.send_message('Completion roles saved. They are assigned after notebook setup and any configured required checklist tasks are complete; resource text is optional and already-completed members are reconciled safely.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='setup',description='See the next steps for staff onboarding setup')
    async def setup_guide(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure onboarding.',ephemeral=True)
        gid=str(interaction.guild.id)
        settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
        roles=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
        state='enabled' if settings and settings['enabled'] else 'disabled'
        text=(f'Onboarding is **{state}**.\n'
            '1. Set the panel and private audit channels with `/onboarding configure`; use shared_panel:true for personal panels in a shared channel.\n'
            '2. Add each trigger role and its notebook category with `/onboarding role` — this is the required per-role configuration.\n'
            '3. Optionally set the guide link with `/notebook guidechannel channel:` and use `/onboarding menu` to edit resources.\n'
            '4. Optionally set completion rewards or checklist tasks. Configured required tasks still gate completion; resource text is optional.\n'
            '5. Use `/onboarding readiness` to inspect permissions, then `/onboarding enable enabled:true`. Existing staff are silently baselined.\n'
            f"Channels: {'configured' if settings and settings['panel_channel_id'] and settings['audit_channel_id'] else 'not configured'} · configured trigger roles: {len(roles)}.\n"
            'Use `/onboarding status` for delivery issues. Shared panels are visible to channel viewers; notebooks and audit remain private.')
        await interaction.response.send_message(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='readiness',description='Check onboarding configuration, permissions and unresolved work')
    async def readiness(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect onboarding readiness.',ephemeral=True)
        label,checks,blockers=await onboarding_readiness_report(self.bot,self.db,interaction.guild)
        content=f"Onboarding readiness: **{label}**\n"+'\n'.join(('PASS · '+x) for x in checks)+('\n'+'\n'.join('BLOCKER · '+x for x in blockers) if blockers else '')
        await interaction.response.send_message(content[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='edit-all',description='Edit optional role-specific onboarding resources in one form')
    async def edit_all(self,interaction:discord.Interaction,role:discord.Role):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can edit onboarding.',ephemeral=True)
        if role.guild.id!=interaction.guild.id:return await interaction.response.send_message('Choose a role in this server.',ephemeral=True)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(str(interaction.guild.id),str(role.id)))
        if not row:return await interaction.response.send_message('Configure this role first with /onboarding role.',ephemeral=True)
        if any(len(row[key] or '')>900 for key in ('welcome','guide','rules','training')):
            return await interaction.response.send_message('A section is longer than this combined editor supports. Use the individual section editor to preserve all text.',ephemeral=True)
        await interaction.response.send_modal(OptionalResourcesModal(self.bot,interaction.guild.id,role.id,row))

    @app_commands.command(name='edit',description='Edit one onboarding resource in a large text box')
    @app_commands.choices(section=[app_commands.Choice(name='Welcome',value='welcome'),app_commands.Choice(name='Guide',value='guide'),
        app_commands.Choice(name='Rules',value='rules'),app_commands.Choice(name='Training',value='training'),
        app_commands.Choice(name='Responsibilities',value='responsibilities'),app_commands.Choice(name='Help and support',value='support')])
    async def edit_resource(self,interaction:discord.Interaction,role:discord.Role,section:app_commands.Choice[str]):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can edit onboarding.',ephemeral=True)
        if role.guild.id!=interaction.guild.id or section.value not in ('welcome','guide','rules','training','responsibilities','support'):
            return await interaction.response.send_message('Choose a configured role and valid section.',ephemeral=True)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(str(interaction.guild.id),str(role.id)))
        if not row:return await interaction.response.send_message('Configure this role first with /onboarding role.',ephemeral=True)
        try:modal=ResourceEditModal(self.bot,interaction.guild.id,role.id,section.value,row[section.value])
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        await interaction.response.send_modal(modal)

    @app_commands.command(name='resources',description='Optionally configure role-specific onboarding content')
    @app_commands.describe(role='Configured staff role',welcome='Optional welcome content',guide='Optional staff guide or link',rules='Optional staff rules or link',training='Optional training materials or link',responsibilities='Optional responsibilities',support='Optional help and support')
    async def resources(self,interaction:discord.Interaction,role:discord.Role,welcome:str='',guide:str='',rules:str='',training:str='',responsibilities:str='',support:str=''):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure resources.',ephemeral=True)
        values=[welcome.strip(),guide.strip(),rules.strip(),training.strip(),responsibilities.strip(),support.strip()]
        if any(len(x)>900 for x in values):return await interaction.response.send_message('Each optional section must be at most 900 characters.',ephemeral=True)
        gid=str(interaction.guild.id);service=self.bot.get_cog('StaffOnboarding')
        async with service.guild_locks.setdefault(gid,asyncio.Lock()):
            changed=await self.db.execute_changed('UPDATE staff_onboarding_roles SET welcome=?,guide=?,rules=?,training=?,responsibilities=?,support=? WHERE guild_id=? AND role_id=?',(*values,gid,str(role.id)))
            if not changed:return await interaction.response.send_message('Configure this staff role first.',ephemeral=True)
            await self.db.execute_changed("""UPDATE staff_onboarding_members SET resources_state='dirty',status=CASE WHEN status='completed' THEN 'accepted' ELSE status END,updated_at=?
                WHERE guild_id=? AND role_id=? AND notebook_id IS NOT NULL AND resources_state='sent'""",(now_epoch(),gid,str(role.id)))
            await service.event(gid,'resources_configured',actor_id=interaction.user.id,role_id=role.id)
        await interaction.response.send_message('Resources saved. Existing bot-owned resource messages will be updated after privacy checks.',ephemeral=True)

    @app_commands.command(name='enable',description='Enable or disable staff-role detection')
    async def enable(self,interaction:discord.Interaction,enabled:bool):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can control onboarding.',ephemeral=True)
        gid=str(interaction.guild.id);service=self.bot.get_cog('StaffOnboarding')
        async with service.guild_locks.setdefault(gid,asyncio.Lock()):
            settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
            if not settings:return await interaction.response.send_message('Configure onboarding channels first.',ephemeral=True)
            roles=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
            if enabled and not roles:
                return await interaction.response.send_message('Configure at least one trigger role and its notebook category first with /onboarding role.',ephemeral=True)
            if enabled:
                for config in roles:
                    role=interaction.guild.get_role(int(config['role_id']))
                    category=interaction.guild.get_channel(int(config['notebook_category_id']))
                    if role is None or not isinstance(category,discord.CategoryChannel) or category.guild.id!=interaction.guild.id:
                        return await interaction.response.send_message(f"Trigger role {config['role_id']} must have a valid role and notebook category configured with /onboarding role.",ephemeral=True)
            if enabled and not settings['enabled']:
                await self.db.execute_changed('UPDATE staff_onboarding_settings SET enabled=1,baseline_ready=0 WHERE guild_id=?',(gid,))
            elif not enabled:await self.db.execute_changed('UPDATE staff_onboarding_settings SET enabled=0 WHERE guild_id=?',(gid,))
            await service.event(gid,'enabled' if enabled else 'disabled',actor_id=interaction.user.id)
        await interaction.response.send_message('Detection enabled. Existing staff are inventoried silently before new hires are announced.' if enabled else 'Detection disabled. Existing notebooks and records were not deleted.',ephemeral=True)

    @app_commands.command(name='status',description='Inspect onboarding and unresolved operations')
    async def status(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect onboarding.',ephemeral=True)
        gid=str(interaction.guild.id);settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
        if not settings:return await interaction.response.send_message('Onboarding is not configured.',ephemeral=True)
        counts=await self.db.fetchall('SELECT status,COUNT(*) n FROM staff_onboarding_members WHERE guild_id=? GROUP BY status',(gid,))
        triggers=await self.db.fetchall("SELECT state,COUNT(*) n FROM staff_onboarding_role_triggers WHERE guild_id=? AND state IN ('queued','active') GROUP BY state",(gid,))
        errors=await self.db.fetchall("""SELECT user_id,status,last_error,thread_state,panel_state,notebook_state,resources_state
            FROM staff_onboarding_members WHERE guild_id=? AND (last_error IS NOT NULL OR thread_state='uncertain'
            OR panel_state='uncertain' OR notebook_state='uncertain' OR resources_state='uncertain') ORDER BY updated_at DESC LIMIT 10""",(gid,))
        events=await self.db.fetchall("SELECT id,kind,delivery FROM staff_onboarding_events WHERE guild_id=? AND delivery IN ('pending','uncertain') ORDER BY id LIMIT 10",(gid,))
        text=f"Detection: {'enabled' if settings['enabled'] else 'disabled'} · baseline {'ready' if settings['baseline_ready'] else 'pending'}\nPanel mode: {settings['panel_mode']} · channel: "+(f"<#{settings['panel_channel_id']}>" if settings['panel_channel_id'] else 'not configured')+'\n'+', '.join(f"{r['status']}: {r['n']}" for r in counts)
        if triggers:text+='\nRole prompts: '+', '.join(f"{r['state']}: {r['n']}" for r in triggers)
        if errors:text+='\nMember issues: '+'; '.join(f"{r['user_id']} ({r['status']}): {r['last_error'] or 'uncertain operation'} [thread {r['thread_state']}, panel {r['panel_state']}, notebook {r['notebook_state']}, resources {r['resources_state']}]" for r in errors)
        if events:text+='\nUndelivered: '+', '.join(f"#{r['id']} {r['kind']} {r['delivery']}" for r in events)
        await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='queue',description='Privately list members with onboarding in progress')
    async def queue(self,interaction:discord.Interaction,page:app_commands.Range[int,1,10000]=1):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ can inspect onboarding.',ephemeral=True)
        gid=str(interaction.guild.id)
        count=await self.db.fetchone("SELECT COUNT(*) AS n FROM staff_onboarding_members WHERE guild_id=? AND status IN ('pending','accepted')",(gid,))
        total=int(count['n'] if count else 0)
        page_size=10
        pages=max(1,(total+page_size-1)//page_size)
        if page>pages:
            return await interaction.response.send_message(f'Choose a page from 1 to {pages}.',ephemeral=True)
        rows=await self.db.fetchall("""SELECT user_id,role_id,status,updated_at FROM staff_onboarding_members
            WHERE guild_id=? AND status IN ('pending','accepted') ORDER BY updated_at ASC,user_id ASC LIMIT ? OFFSET ?""",
            (gid,page_size,(page-1)*page_size))
        if not rows:
            return await interaction.response.send_message('No members are currently in the onboarding queue.',ephemeral=True)
        lines=[]
        for row in rows:
            role=interaction.guild.get_role(int(row['role_id'])) if str(row['role_id'] or '').isdigit() else None
            role_label=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(role.name.split())))[:80] if role else f"role {row['role_id'] or 'unknown'}"
            user_id=str(row['user_id'] or '')
            user_label=user_id if user_id.isascii() and user_id.isdigit() and 1<=len(user_id)<=24 else 'unknown'
            updated=f"<t:{int(row['updated_at'])}:R>" if row['updated_at'] else 'unknown'
            lines.append(f"`{user_label}` · {row['status']} · {role_label} · updated {updated}")
        embed=discord.Embed(title='Onboarding queue',description='\n'.join(lines),color=0x5865f2)
        embed.set_footer(text=f'{total} active record(s) · page {page}/{pages} · oldest update first')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='admin',description='Restart, approve or cancel a member’s onboarding')
    @app_commands.choices(action=[app_commands.Choice(name='Restart consent panel',value='restart'),app_commands.Choice(name='Approve and start onboarding',value='approve'),app_commands.Choice(name='Cancel onboarding',value='cancel')])
    async def admin(self,interaction:discord.Interaction,member:discord.Member,action:app_commands.Choice[str]):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can manage onboarding.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('StaffOnboarding').admin(interaction.guild,member,action.value,interaction.user.id)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='task-add',description='Add a required or optional task for a configured role')
    async def task_add(self,interaction:discord.Interaction,role:discord.Role,title:str,required:bool=True):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure tasks.',ephemeral=True)
        if role.guild.id!=interaction.guild.id:return await interaction.response.send_message('Choose a role from this server.',ephemeral=True)
        from core.onboarding_checklist import add_task
        try:task=await add_task(self.db,interaction.guild.id,role.id,title,required,interaction.user.id)
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        await interaction.response.send_message(f'Task #{task} added.' if task else 'Configure this onboarding trigger role first.',ephemeral=True)

    @app_commands.command(name='task-remove',description='Retire a checklist task while preserving its history')
    async def task_remove(self,interaction:discord.Interaction,task_id:int):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure tasks.',ephemeral=True)
        from core.onboarding_checklist import remove_task
        changed=await remove_task(self.db,interaction.guild.id,task_id,interaction.user.id)
        await interaction.response.send_message('Task retired; history was retained.' if changed else 'Active task not found.',ephemeral=True)

    @app_commands.command(name='progress',description='View your private onboarding checklist progress')
    async def progress(self,interaction:discord.Interaction,page:app_commands.Range[int,1]=1):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server members only.',ephemeral=True)
        from core.onboarding_checklist import progress
        member,rows=await progress(self.db,interaction.guild.id,interaction.user.id)
        if not member or not any(str(r.id)==member['role_id'] for r in interaction.user.roles):return await interaction.response.send_message('No active onboarding checklist for one of your current roles.',ephemeral=True)
        pages=max(1,(len(rows)+7)//8)
        if page>pages:return await interaction.response.send_message(f'Choose a page from 1 to {pages}.',ephemeral=True)
        required=[r for r in rows if r['required']];done=sum(r['completed'] for r in required)
        details='\n'.join(f"{'✓' if r['completed'] else '○'} #{r['id']} {'Required' if r['required'] else 'Optional'} — {r['title']}" for r in rows[(page-1)*8:page*8]) or 'No tasks configured.'
        text=f"Checklist required tasks: {done}/{len(required)} · Page {page}/{pages}\nNotebook: {member['notebook_state']} · Optional resource content: {member['resources_state']}\n\n{details}\n\nUse /onboarding task-check to update your own tasks. Onboarding completes after notebook setup and any configured required tasks are ready; resource text is optional."
        await interaction.response.send_message(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='task-check',description='Mark one of your onboarding tasks done or not done')
    async def task_check(self,interaction:discord.Interaction,task_id:int,completed:bool=True):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server members only.',ephemeral=True)
        from core.onboarding_checklist import progress,set_progress
        member,_=await progress(self.db,interaction.guild.id,interaction.user.id)
        if not member or not any(str(r.id)==member['role_id'] for r in interaction.user.roles):return await interaction.response.send_message('No active onboarding checklist for one of your current roles.',ephemeral=True)
        changed=await set_progress(self.db,interaction.guild.id,interaction.user.id,task_id,completed,interaction.user.id)
        complete=False
        if changed:
            service=self.bot.get_cog('StaffOnboarding')
            if service:complete=await service.maybe_complete(interaction.guild,interaction.user.id)
        result='Task updated.' if changed else 'Task not found in your current onboarding.'
        if complete:result+=' All requirements are now met; onboarding is complete.'
        await interaction.response.send_message(result,ephemeral=True)

    @app_commands.command(name='task-override',description='Audit a manager override of a member checklist task')
    async def task_override(self,interaction:discord.Interaction,member:discord.Member,task_id:int,completed:bool,reason:str):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can override tasks.',ephemeral=True)
        if member.guild.id!=interaction.guild.id:return await interaction.response.send_message('Choose a member from this server.',ephemeral=True)
        from core.onboarding_checklist import set_progress
        try:changed=await set_progress(self.db,interaction.guild.id,member.id,task_id,completed,interaction.user.id,manager_override=True,reason=reason)
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        complete=False
        if changed:
            service=self.bot.get_cog('StaffOnboarding')
            if service:complete=await service.maybe_complete(interaction.guild,member.id)
        result='Override saved with an audit event.' if changed else 'Task or active onboarding record not found.'
        if complete:result+=' All requirements are now met; onboarding is complete.'
        await interaction.response.send_message(result,ephemeral=True)

    @app_commands.command(name='completion-status',description='Inspect onboarding completion-role assignment states')
    async def completion_status(self,interaction:discord.Interaction,member:discord.Member):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect onboarding completion roles.',ephemeral=True)
        rows=await self.db.fetchall('SELECT onboarding_role_id,completion_role_id,state,error FROM staff_onboarding_completion_role_intents WHERE guild_id=? AND user_id=? ORDER BY onboarding_role_id,completion_role_id',(str(interaction.guild.id),str(member.id)))
        text='\n'.join(f"Onboarding <@&{r['onboarding_role_id']}> → <@&{r['completion_role_id']}>: {r['state']}"+(f" · {r['error']}" if r['error'] else '') for r in rows) or 'No completion-role assignments recorded.'
        await interaction.response.send_message(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='completion-resolve',description='Reconcile or explicitly retry a completion-role assignment')
    @app_commands.choices(action=[app_commands.Choice(name='Retry definite failure',value='retry_failed'),app_commands.Choice(name='Record role as applied after inspection',value='mark_applied'),app_commands.Choice(name='Mark manually resolved',value='mark_resolved')])
    @app_commands.describe(confirm='Required for manual resolution; inspect the member first')
    async def completion_resolve(self,interaction:discord.Interaction,member:discord.Member,onboarding_role:discord.Role,completion_role:discord.Role,action:app_commands.Choice[str],confirm:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve onboarding role assignments.',ephemeral=True)
        if member.guild.id!=interaction.guild.id or onboarding_role.guild.id!=interaction.guild.id or completion_role.guild.id!=interaction.guild.id:
            return await interaction.response.send_message('Choose the member and roles from this server.',ephemeral=True)
        if action.value=='mark_resolved' and not confirm:
            return await interaction.response.send_message('Set confirm:true only after you have manually handled or investigated this assignment.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        from core.onboarding_completion import resolve_intent
        try:fresh=await interaction.guild.fetch_member(member.id)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return await interaction.followup.send('Could not fetch the member; nothing changed.',ephemeral=True)
        has_role=any(r.id==completion_role.id for r in fresh.roles)
        if action.value=='mark_applied' and not has_role:return await interaction.followup.send('That role is currently absent; no state changed.',ephemeral=True)
        if action.value=='retry_failed' and has_role:return await interaction.followup.send('The role is already present. Choose “Record role as applied after inspection”.',ephemeral=True)
        changed=await resolve_intent(self.db,interaction.guild.id,member.id,onboarding_role.id,completion_role.id,interaction.user.id,action.value)
        if not changed:return await interaction.followup.send('The intent is not in a state that permits this action. Inspect /onboarding completion-status.',ephemeral=True)
        if action.value=='retry_failed':
            service=self.bot.get_cog('StaffOnboarding')
            await service.process_completion_roles(interaction.guild,member.id)
        await interaction.followup.send('Completion-role delivery state updated. Uncertain operations are not automatically resent.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve',description='Verify an uncertain onboarding thread, notebook or message')
    @app_commands.choices(kind=[app_commands.Choice(name='Private onboarding thread',value='thread'),app_commands.Choice(name='Consent panel message',value='panel'),app_commands.Choice(name='Private notebook',value='notebook'),app_commands.Choice(name='Notebook resource message',value='resources')])
    @app_commands.describe(object_id='ID of the found Discord object',confirm_missing='After inspecting Discord, confirm no matching object exists')
    async def resolve(self,interaction:discord.Interaction,member:discord.User,kind:app_commands.Choice[str],object_id:str=None,confirm_missing:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve onboarding.',ephemeral=True)
        if object_id and not object_id.isdigit():return await interaction.response.send_message('The object ID must be numeric.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        service=self.bot.get_cog('StaffOnboarding')
        result=await service.resolve(interaction.guild,member,kind.value,int(object_id) if object_id else None,confirm_missing)
        await service.event(interaction.guild.id,'admin_resolve_attempt',uid=member.id,actor_id=interaction.user.id,detail=kind.value)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-part',description='Resolve an unconfirmed long-resource message')
    @app_commands.choices(section=[app_commands.Choice(name=k.title(),value=k) for k in ('welcome','guide','rules','training','responsibilities','support')])
    @app_commands.describe(part='One-based part number',message_id='ID of an existing matching bot message',confirm_missing='After inspecting all channel history, confirm that no matching message exists')
    async def resolve_part(self,interaction:discord.Interaction,member:discord.User,section:app_commands.Choice[str],part:int,message_id:str=None,confirm_missing:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve onboarding.',ephemeral=True)
        if message_id and not message_id.isdigit():return await interaction.response.send_message('Message ID must be numeric.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        service=self.bot.get_cog('StaffOnboarding')
        result=await service.resolve_resource_part(interaction.guild,member,section.value,part,int(message_id) if message_id else None,confirm_missing)
        await service.event(interaction.guild.id,'admin_resolve_part_attempt',uid=member.id,actor_id=interaction.user.id,detail=f'{section.value}:{part}')
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='delivery',description='Resolve an unconfirmed staff announcement or private notice')
    async def delivery(self,interaction:discord.Interaction,event_id:int,message_id:str=None,confirm_missing:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve deliveries.',ephemeral=True)
        if message_id and not message_id.isdigit():return await interaction.response.send_message('Message ID must be numeric.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        service=self.bot.get_cog('StaffOnboarding')
        result=await service.resolve_event(interaction.guild,event_id,int(message_id) if message_id else None,confirm_missing)
        await service.event(interaction.guild.id,'admin_delivery_resolve_attempt',actor_id=interaction.user.id,detail=str(event_id))
        await interaction.followup.send(result,ephemeral=True)
