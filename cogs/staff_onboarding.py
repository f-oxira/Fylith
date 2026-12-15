"""Private staff onboarding service. Incomplete until integration and review."""
from __future__ import annotations
import asyncio
import json
import logging
import secrets
import aiohttp
import discord
from discord import app_commands, ui
from discord.ext import commands
from core.config_store import load_config
from core.database import now_epoch
from core.interaction_errors import SafeView
from core.staff_onboarding import choose_staff_role, notebook_name, private_notebook_overwrites, notebook_is_private, private_thread_parent_safe, overwrite_fingerprint, resource_embed, notebook_welcome_embed, validate_template
from core.onboarding_completion import mark_complete as mark_onboarding_complete, pending_intents as pending_completion_roles, set_intent_state as set_completion_role_state
from cogs.private_strikes import is_manager, safe_review_channel
from cogs.tickets import sensitive_manager, sensitive_manager_roles

log=logging.getLogger('bot.staff_onboarding')


class OnboardingView(SafeView):
    def __init__(self,bot,gid,uid):
        super().__init__(timeout=None)
        self.bot,self.gid,self.uid=bot,str(gid),str(uid)
        for label,style,value in [('Yes — begin onboarding',discord.ButtonStyle.success,'yes'),('No — not right now',discord.ButtonStyle.secondary,'no')]:
            button=ui.Button(label=label,style=style,custom_id=f'staff-onboarding:{self.gid}:{self.uid}:{value}')
            async def callback(interaction,decision=value):
                await self.decide(interaction,decision)
            button.callback=callback
            self.add_item(button)

    async def decide(self,interaction,decision):
        if not interaction.guild or str(interaction.guild.id)!=self.gid:
            return await interaction.response.send_message('This onboarding panel belongs to another server.',ephemeral=True)
        actor_id=str(interaction.user.id)
        is_target=actor_id==self.uid
        if not is_target and not await is_manager(interaction,self.bot.db):
            return await interaction.response.send_message('Only the staff member this panel belongs to or a Manager+ can use it.',ephemeral=True)
        if is_target:
            member=interaction.user
        else:
            member=interaction.guild.get_member(int(self.uid))
            if member is None:
                try:member=await interaction.guild.fetch_member(int(self.uid))
                except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):member=None
            if member is None:
                return await interaction.response.send_message('The staff member could not be verified. Ask a manager to review onboarding.',ephemeral=True)
        service=self.bot.get_cog('StaffOnboarding')
        if not service:return await interaction.response.send_message('Onboarding is unavailable.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await service.decide(interaction.guild,member,interaction.channel_id,interaction.message.id,decision,actor_id=actor_id)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class StaffOnboarding(commands.Cog):
    def __init__(self,bot):
        self.bot,self.db=bot,bot.db
        self.guild_locks={};self.member_locks={};self.completion_locks={};self.task=None
        self.event_cursors={}

    async def maybe_complete(self,guild,user_id):
        """Complete after notebook setup and any configured required checklist items are ready."""
        await mark_onboarding_complete(self.db,guild.id,user_id)
        row=await self.db.fetchone('SELECT status FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(str(guild.id),str(user_id)))
        return bool(row and row['status']=='completed')

    async def process_completion_roles(self,guild,user_id=None):
        rows=await pending_completion_roles(self.db,guild.id,limit=50)
        for row in rows:
            if user_id is not None and str(row['user_id'])!=str(user_id):
                continue
            key=(str(guild.id),str(row['user_id']),str(row['completion_role_id']))
            async with self.member_lock(guild.id,row['user_id']):
                async with self.completion_locks.setdefault(key,asyncio.Lock()):
                    current=await self.db.fetchone('SELECT status,role_id FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(str(guild.id),str(row['user_id'])))
                    if not current or current['status']!='completed' or str(current['role_id'])!=str(row['onboarding_role_id']):
                        await set_completion_role_state(self.db,guild.id,row['user_id'],row['onboarding_role_id'],row['completion_role_id'],'cancelled','Onboarding is no longer completed for this role.')
                        continue
                    try:
                        member=await guild.fetch_member(int(row['user_id']))
                    except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
                        continue
                    if not any(str(held.id)==str(row['onboarding_role_id']) for held in member.roles):
                        await set_completion_role_state(self.db,guild.id,row['user_id'],row['onboarding_role_id'],row['completion_role_id'],'cancelled','Member no longer holds the onboarding role.')
                        continue
                    role=guild.get_role(int(row['completion_role_id']))
                    if role is None or role.managed or guild.me is None or not guild.me.guild_permissions.manage_roles or role>=guild.me.top_role:
                        await set_completion_role_state(self.db,guild.id,row['user_id'],row['onboarding_role_id'],row['completion_role_id'],'failed','Role missing, managed, or above bot hierarchy.')
                        continue
                    if role in member.roles:
                        await set_completion_role_state(self.db,guild.id,row['user_id'],row['onboarding_role_id'],row['completion_role_id'],'applied')
                        continue
                    claimed=await self.db.execute_changed("UPDATE staff_onboarding_completion_role_intents SET state='applying',updated_at=?,error=NULL WHERE guild_id=? AND user_id=? AND onboarding_role_id=? AND completion_role_id=? AND state='pending'",(now_epoch(),str(guild.id),str(row['user_id']),str(row['onboarding_role_id']),str(row['completion_role_id'])))
                    if not claimed:
                        continue
                    try:
                        await member.add_roles(role,reason='Staff onboarding completed')
                    except discord.Forbidden:
                        state,error='failed','Discord denied the completion role assignment.'
                    except Exception:
                        state,error='uncertain','Role assignment unconfirmed; inspect current roles before resolving.'
                    else:
                        state,error='applied',None
                    await set_completion_role_state(self.db,guild.id,row['user_id'],row['onboarding_role_id'],row['completion_role_id'],state,error)
                    await self.event(guild.id,'completion_role_'+state,uid=row['user_id'],role_id=row['completion_role_id'],detail=error)

    def member_lock(self,gid,uid):return self.member_locks.setdefault((str(gid),str(uid)),asyncio.Lock())

    async def event(self,gid,kind,*,uid=None,role_id=None,actor_id=None,detail=None,delivery='none',destination=None):
        return await self.db.execute("""INSERT INTO staff_onboarding_events(guild_id,user_id,actor_id,role_id,kind,created_at,detail,delivery,destination_id)
            VALUES(?,?,?,?,?,?,?,?,?)""",(str(gid),str(uid) if uid is not None else None,str(actor_id) if actor_id is not None else None,
            str(role_id) if role_id is not None else None,kind,now_epoch(),detail,delivery,str(destination) if destination else None))

    async def update(self,gid,uid,**values):
        allowed={'role_id','status','notebook_id','notebook_marker','notebook_state','resources_message_id','resources_state','thread_id','thread_marker','thread_state','panel_message_id','panel_state','panel_channel_id','last_error'}
        if not values or not set(values)<=allowed:raise ValueError('Invalid onboarding update')
        values['updated_at']=now_epoch()
        await self.db.execute('UPDATE staff_onboarding_members SET '+','.join(f'{k}=?' for k in values)+' WHERE guild_id=? AND user_id=?',(*values.values(),str(gid),str(uid)))

    async def cog_load(self):
        for col in ('thread_state','notebook_state','panel_state','resources_state'):
            await self.db.execute_changed(f"UPDATE staff_onboarding_members SET {col}='uncertain',last_error='Interrupted operation requires manager review',updated_at=? WHERE {col} IN ('creating','sending','editing','archiving')",(now_epoch(),))
        await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='uncertain' WHERE delivery='sending'")
        await self.db.execute_changed("UPDATE staff_onboarding_resource_parts SET state='uncertain' WHERE state IN ('sending','editing')")
        await self.db.execute_changed("""UPDATE staff_onboarding_members SET resources_state='uncertain',last_error='Interrupted resource part delivery requires manager review',updated_at=?
            WHERE EXISTS (SELECT 1 FROM staff_onboarding_resource_parts p WHERE p.guild_id=staff_onboarding_members.guild_id AND p.user_id=staff_onboarding_members.user_id AND p.state='uncertain')""",(now_epoch(),))
        rows=await self.db.fetchall("SELECT guild_id,user_id,panel_message_id FROM staff_onboarding_members WHERE panel_message_id IS NOT NULL AND panel_state='sent'")
        for row in rows:self.bot.add_view(OnboardingView(self.bot,row['guild_id'],row['user_id']),message_id=int(row['panel_message_id']))
        self.task=asyncio.create_task(self.worker())

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass

    async def baseline(self,guild,*,exclude_user_ids=()):
        """Inventory existing staff silently, except members with a live new-role event."""
        gid=str(guild.id)
        excluded={str(uid) for uid in exclude_user_ids}
        if not guild.chunked:
            try:await guild.chunk(cache=True)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return False
        if not guild.chunked:return False
        roles=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
        if not roles:return False
        queued_grants=await self.db.fetchall("SELECT DISTINCT user_id FROM staff_onboarding_role_grants WHERE guild_id=? AND state='queued'",(gid,))
        excluded.update(str(row['user_id']) for row in queued_grants)
        members=[(str(m.id),choose_staff_role(m,roles)) for m in guild.members if not m.bot and str(m.id) not in excluded]
        configured={str(role['role_id']) for role in roles}
        held_by_user={str(m.id):[str(role.id) for role in m.roles if str(role.id) in configured] for m in guild.members if not m.bot and str(m.id) not in excluded}
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                settings=c.execute('SELECT enabled,baseline_ready,panel_mode FROM staff_onboarding_settings WHERE guild_id=?',(gid,)).fetchone()
                if not settings or not settings['enabled'] or settings['baseline_ready']:
                    c.rollback();return False
                for uid,role in members:
                    if role is None:continue
                    old=c.execute('SELECT role_id,notebook_id FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid)).fetchone()
                    if old:
                        c.execute("UPDATE staff_onboarding_members SET role_id=?,status=CASE WHEN notebook_id IS NOT NULL AND role_id IS NOT ? AND status='completed' THEN 'accepted' ELSE status END,notebook_state=CASE WHEN notebook_id IS NOT NULL AND role_id IS NOT ? AND notebook_state IN ('ready','archived') THEN 'dirty' ELSE notebook_state END,resources_state=CASE WHEN notebook_id IS NOT NULL AND role_id IS NOT ? AND resources_state='sent' THEN 'dirty' ELSE resources_state END,updated_at=? WHERE guild_id=? AND user_id=?",(role['role_id'],role['role_id'],role['role_id'],role['role_id'],now_epoch(),gid,uid))
                    else:
                        c.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,updated_at) VALUES(?,?,?,'baseline',?)",(gid,uid,role['role_id'],now_epoch()))
                    if settings['panel_mode']=='shared':
                        stamp=now_epoch()
                        for held_role in held_by_user[uid]:
                            c.execute("INSERT OR IGNORE INTO staff_onboarding_role_triggers(guild_id,user_id,role_id,state,created_at,updated_at) VALUES(?,?,?,'baseline',?,?)",(gid,uid,held_role,stamp,stamp))
                c.execute('UPDATE staff_onboarding_settings SET baseline_ready=1 WHERE guild_id=?',(gid,))
                c.execute("INSERT INTO staff_onboarding_events(guild_id,kind,created_at,detail) VALUES(?,'baseline',?,'Existing staff inventoried without announcements')",(gid,now_epoch()))
                c.commit()
            except Exception:c.rollback();raise
        await self.process_pending_role_grants(guild)
        return True

    async def process_pending_role_grants(self,guild):
        """Promote explicit first-role events deferred while baseline was incomplete."""
        gid=str(guild.id)
        rows=await self.db.fetchall("SELECT * FROM staff_onboarding_role_grants WHERE guild_id=? AND state='queued' ORDER BY created_at,user_id,role_id",(gid,))
        users={str(row['user_id']) for row in rows}
        for uid in users:
            member=guild.get_member(int(uid))
            if member is None:
                try:member=await guild.fetch_member(int(uid))
                except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):continue
            grants=[row for row in rows if str(row['user_id'])==uid]
            held={str(role.id) for role in member.roles}
            active=[row for row in grants if str(row['role_id']) in held]
            if active:
                await self.observe(guild,member)
            stamp=now_epoch()
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    for grant in grants:
                        state='processed' if str(grant['role_id']) in held else 'cancelled'
                        c.execute("UPDATE staff_onboarding_role_grants SET state=?,updated_at=? WHERE guild_id=? AND user_id=? AND role_id=? AND state='queued'",(state,stamp,gid,uid,str(grant['role_id'])))
                    c.commit()
                except Exception:c.rollback();raise

    async def observe(self,guild,member):
        if member.bot:return
        gid,uid=str(guild.id),str(member.id)
        async with self.member_lock(gid,uid):
            roles=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
            chosen=choose_staff_role(member,roles);role_id=chosen['role_id'] if chosen else None
            # The observation and its outbox events commit together. A crash
            # cannot record a new hire while silently losing its announcement.
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    settings=c.execute('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,)).fetchone()
                    if not settings or not settings['enabled'] or not settings['baseline_ready']:
                        c.rollback();return
                    row=c.execute('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid)).fetchone()
                    stamp=now_epoch()
                    if settings['panel_mode']=='shared':
                        configured={str(r['role_id']) for r in roles}
                        held={str(r.id) for r in member.roles if str(r.id) in configured}
                        # Record each held trigger independently, even when the highest role is unchanged.
                        for role in sorted(held):
                            c.execute("INSERT OR IGNORE INTO staff_onboarding_role_triggers(guild_id,user_id,role_id,state,created_at,updated_at) VALUES(?,?,?,'queued',?,?)",(gid,uid,role,stamp,stamp))
                        queued=c.execute("SELECT role_id FROM staff_onboarding_role_triggers WHERE guild_id=? AND user_id=? AND state='queued'",(gid,uid)).fetchall()
                        for item in queued:
                            if item['role_id'] not in held:
                                c.execute("DELETE FROM staff_onboarding_role_triggers WHERE guild_id=? AND user_id=? AND role_id=? AND state='queued'",(gid,uid,item['role_id']))
                        if row and row['trigger_role_id'] and row['trigger_role_id'] not in held and row['panel_state'] in ('none','sent'):
                            c.execute("UPDATE staff_onboarding_role_triggers SET state='cancelled',updated_at=? WHERE guild_id=? AND user_id=? AND role_id=? AND state='active'",(stamp,gid,uid,row['trigger_role_id']))
                            c.execute("UPDATE staff_onboarding_members SET trigger_role_id=NULL,panel_message_id=NULL,panel_channel_id=NULL,panel_state='none',status=CASE WHEN status='pending' THEN 'baseline' ELSE status END,updated_at=? WHERE guild_id=? AND user_id=?",(stamp,gid,uid))
                            row=c.execute('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid)).fetchone()
                    if (not row and not role_id) or (row and row['role_id']==role_id):
                        c.commit();return
                    def event(kind,role,detail=None,delivery='none',destination=None):
                        c.execute("""INSERT INTO staff_onboarding_events(guild_id,user_id,role_id,kind,created_at,detail,delivery,destination_id)
                            VALUES(?,?,?,?,?,?,?,?)""",(gid,uid,role,kind,stamp,detail,delivery,destination))
                    if not row:
                        c.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,updated_at) VALUES(?,?,?,'pending',?)",(gid,uid,role_id,stamp))
                        event('staff_added',role_id)
                        if settings['announcements_enabled'] and settings['announcement_channel_id']:
                            event('welcome',role_id,delivery='pending',destination=settings['announcement_channel_id'])
                    elif role_id is None:
                        c.execute("UPDATE staff_onboarding_members SET role_id=NULL,status='removed',last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=?",(stamp,gid,uid))
                        c.execute("UPDATE staff_onboarding_events SET delivery='cancelled' WHERE guild_id=? AND user_id=? AND kind='welcome' AND delivery='pending'",(gid,uid))
                        event('staff_removed',row['role_id'],delivery='pending' if settings['audit_channel_id'] else 'none',destination=settings['audit_channel_id'])
                    elif row['role_id'] is None:
                        notebook_state='dirty' if row['notebook_id'] and row['notebook_state'] in ('ready','archived') else row['notebook_state']
                        resources_state='dirty' if row['notebook_id'] and row['resources_state']=='sent' else row['resources_state']
                        # A role being granted again is a fresh onboarding trigger,
                        # not a silent baseline. Retire the previous consent panel
                        # and queue shared-mode prompts again unless delivery is
                        # uncertain and requires manager recovery.
                        reset_panel=row['panel_state'] in ('none','sent')
                        if settings['panel_mode']=='shared' and reset_panel:
                            for held_role in sorted(held):
                                c.execute("""INSERT INTO staff_onboarding_role_triggers(guild_id,user_id,role_id,state,created_at,updated_at)
                                    VALUES(?,?,?,'queued',?,?) ON CONFLICT(guild_id,user_id,role_id) DO UPDATE SET state='queued',updated_at=excluded.updated_at
                                    WHERE staff_onboarding_role_triggers.state IN ('baseline','cancelled','declined','accepted')""",(gid,uid,held_role,stamp,stamp))
                        c.execute("""UPDATE staff_onboarding_members SET role_id=?,status='pending',trigger_role_id=NULL,
                            panel_message_id=CASE WHEN ? THEN NULL ELSE panel_message_id END,
                            panel_channel_id=CASE WHEN ? THEN NULL ELSE panel_channel_id END,
                            panel_state=CASE WHEN ? THEN 'none' ELSE panel_state END,
                            notebook_state=?,resources_state=?,last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=?""",
                            (role_id,int(reset_panel),int(reset_panel),int(reset_panel),notebook_state,resources_state,stamp,gid,uid))
                        event('staff_returned',role_id)
                        if settings['announcements_enabled'] and settings['announcement_channel_id']:
                            event('welcome',role_id,delivery='pending',destination=settings['announcement_channel_id'])
                    else:
                        notebook_state='dirty' if row['notebook_id'] and row['notebook_state'] not in ('uncertain','creating','editing','archiving') else row['notebook_state']
                        resources_state='dirty' if row['notebook_id'] and row['resources_state'] not in ('uncertain','sending','editing') else row['resources_state']
                        c.execute("UPDATE staff_onboarding_members SET role_id=?,notebook_state=?,resources_state=?,status=CASE WHEN status='completed' AND notebook_id IS NOT NULL THEN 'accepted' ELSE status END,last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=?",(role_id,notebook_state,resources_state,stamp,gid,uid))
                        c.execute("UPDATE staff_onboarding_events SET role_id=? WHERE guild_id=? AND user_id=? AND kind='welcome' AND delivery='pending'",(role_id,gid,uid))
                        event('staff_role_changed',role_id,detail=f"Previous role {row['role_id']}")
                    c.commit()
                except Exception:c.rollback();raise

    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        before_roles={str(r.id) for r in before.roles}
        after_roles={str(r.id) for r in after.roles}
        if before_roles==after_roles:return
        guild=after.guild;gid=str(guild.id);uid=str(after.id)
        try:
            async with self.guild_locks.setdefault(gid,asyncio.Lock()):
                settings=await self.db.fetchone('SELECT enabled,baseline_ready FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
                if settings and settings['enabled'] and not settings['baseline_ready']:
                    configured=await self.db.fetchall('SELECT role_id FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
                    configured_ids={str(row['role_id']) for row in configured}
                    added_staff_roles=(after_roles-before_roles)&configured_ids
                    first_staff_grant=bool(added_staff_roles) and not (before_roles&configured_ids)
                    tracked=await self.db.fetchone('SELECT 1 FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
                    if first_staff_grant and not tracked:
                        stamp=now_epoch()
                        for role_id in added_staff_roles:
                            await self.db.execute("""INSERT OR IGNORE INTO staff_onboarding_role_grants(guild_id,user_id,role_id,state,created_at,updated_at)
                                VALUES(?,?,?,'queued',?,?)""",(gid,uid,role_id,stamp,stamp))
                        # Keep this explicit first-role event durable if the
                        # guild cannot be fully chunked yet; baseline will exclude
                        # and promote it once inventory succeeds.
                        await self.baseline(guild,exclude_user_ids={uid})
                await self.observe(guild,after)
                settings=await self.db.fetchone('SELECT enabled,baseline_ready FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
                if settings and settings['enabled'] and settings['baseline_ready']:
                    async with self.member_lock(gid,uid):
                        await self.process_member(guild,uid)
                    await self.deliver_events(guild)
        except asyncio.CancelledError:raise
        except Exception:
            log.exception('Role update onboarding failed for guild %s user %s (added roles: %s)',gid,uid,','.join(sorted(after_roles-before_roles)))

    async def reconcile_guild(self,guild):
        gid=str(guild.id)
        async with self.guild_locks.setdefault(gid,asyncio.Lock()):
            setting=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
            if not setting or not setting['enabled']:return
            if not setting['baseline_ready']:
                if not await self.baseline(guild):return
                setting=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
                if not setting or not setting['enabled'] or not setting['baseline_ready']:return
            await self.process_pending_role_grants(guild)
            if not guild.chunked:
                try:await guild.chunk(cache=True)
                except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return
            if not guild.chunked:return
            for member in guild.members:await self.observe(guild,member)
            # A departed member has no current roles. Never infer departure from
            # an incomplete member cache; this path requires a complete chunk.
            present={str(m.id) for m in guild.members}
            rows=await self.db.fetchall("SELECT * FROM staff_onboarding_members WHERE guild_id=? AND role_id IS NOT NULL",(gid,))
            for row in rows:
                if row['user_id'] not in present:
                    from types import SimpleNamespace
                    await self.observe(guild,SimpleNamespace(id=int(row['user_id']),bot=False,roles=[]))
            rows=await self.db.fetchall("""SELECT m.* FROM staff_onboarding_members m WHERE m.guild_id=? AND
                (m.status IN ('pending','accepted','removed') OR m.notebook_state='dirty' OR m.resources_state='dirty'
                 OR (m.role_id IS NOT NULL AND EXISTS (SELECT 1 FROM staff_onboarding_role_triggers t WHERE t.guild_id=m.guild_id AND t.user_id=m.user_id AND t.state='queued')))""",(gid,))
            for row in rows:
                async with self.member_lock(gid,row['user_id']):
                    try:await self.process_member(guild,row['user_id'])
                    except asyncio.CancelledError:raise
                    except Exception:log.exception('Onboarding processing failed for guild %s user %s',gid,row['user_id'])
            await self.deliver_events(guild)

    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    rows=await self.db.fetchall('''SELECT s.guild_id,s.enabled FROM staff_onboarding_settings s WHERE s.enabled=1 OR EXISTS (
                        SELECT 1 FROM staff_onboarding_members m WHERE m.guild_id=s.guild_id AND
                        ((m.thread_id IS NOT NULL AND m.thread_state='ready') OR (m.notebook_id IS NOT NULL AND m.notebook_state IN ('ready','archived'))))''')
                    for row in rows:
                        guild=self.bot.get_guild(int(row['guild_id']))
                        if guild:
                            if row['enabled']:await self.reconcile_guild(guild)
                            await self.process_completion_roles(guild)
                            await self.monitor_guild(guild)
                            if not row['enabled']:await self.deliver_events(guild)
            except asyncio.CancelledError:raise
            except Exception:log.exception('Staff onboarding worker failed')
            await asyncio.sleep(30)

    async def privacy_issue(self,gid,uid,kind,object_id,detail,expected_state='ready'):
        """Atomically stop use and enqueue a single audit alert per incident."""
        state_col,id_col={'thread':('thread_state','thread_id'),'notebook':('notebook_state','notebook_id')}[kind]
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                changed=c.execute(f"UPDATE staff_onboarding_members SET {state_col}='uncertain',last_error=?,updated_at=? WHERE guild_id=? AND user_id=? AND {state_col}=? AND {id_col}=?",(detail,now_epoch(),str(gid),str(uid),expected_state,str(object_id))).rowcount
                if not changed:c.rollback();return False
                settings=c.execute('SELECT audit_channel_id FROM staff_onboarding_settings WHERE guild_id=?',(str(gid),)).fetchone()
                destination=settings['audit_channel_id'] if settings else None
                c.execute("""INSERT INTO staff_onboarding_events(guild_id,user_id,kind,created_at,detail,delivery,destination_id)
                    VALUES(?,?,?,?,?,?,?)""",(str(gid),str(uid),'privacy_'+kind,now_epoch(),detail,'pending' if destination else 'none',destination))
                c.commit();return True
            except Exception:c.rollback();raise

    async def monitor_guild(self,guild):
        """Periodically detect, but never automatically rewrite, private objects.

        Discord events and polling cannot prevent a transient exposure. A
        failed fetch is an uncertainty, not proof an exposure happened. Existing
        objects are checked even if new-onboarding detection is disabled.
        """
        gid=str(guild.id)
        async with self.guild_locks.setdefault(gid,asyncio.Lock()):
            if not guild.chunked:
                try:await guild.chunk(cache=True)
                except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return
            if not guild.chunked:return
            rows=await self.db.fetchall("""SELECT user_id FROM staff_onboarding_members WHERE guild_id=? AND
                ((thread_id IS NOT NULL AND thread_state='ready') OR (notebook_id IS NOT NULL AND notebook_state IN ('ready','archived'))) ORDER BY user_id""",(gid,))
            for item in rows:
                async with self.member_lock(gid,item['user_id']):
                    try:await self.monitor_member(guild,item['user_id'])
                    except asyncio.CancelledError:raise
                    except Exception:log.exception('Onboarding privacy monitoring failed for guild %s user %s',gid,item['user_id'])

    async def monitor_member(self,guild,uid):
        gid,uid=str(guild.id),str(uid)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
        settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
        if not row or not settings:return
        if row['thread_id'] and row['thread_state']=='ready':
            try:
                if not settings['panel_channel_id']:raise ValueError('Missing parent')
                parent=await guild.fetch_channel(int(settings['panel_channel_id']))
                thread=await guild.fetch_channel(int(row['thread_id']))
                safe=isinstance(parent,discord.TextChannel) and parent.guild.id==guild.id and await self.private_thread_verified(guild,thread,parent,uid,row['thread_marker'])
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):safe=False
            if not safe:await self.privacy_issue(gid,uid,'thread',row['thread_id'],'Private onboarding thread privacy could not be verified; inspect immediately and resolve. No permissions were changed.')
        if row['notebook_id'] and row['notebook_state'] in ('ready','archived'):
            try:
                channel=await guild.fetch_channel(int(row['notebook_id']))
                role_id=row['role_id']
                if row['notebook_state']=='archived':
                    removed=await self.db.fetchone("SELECT role_id FROM staff_onboarding_events WHERE guild_id=? AND user_id=? AND kind='staff_removed' ORDER BY id DESC LIMIT 1",(gid,uid))
                    role_id=removed['role_id'] if removed else None
                config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,role_id))
                cfg=await load_config(self.db,gid)
                managers=sensitive_manager_roles(guild,cfg)
                senior=guild.get_role(int(config['senior_role_id'])) if config and config['senior_role_id'] else None
                safe=(isinstance(channel,discord.TextChannel) and channel.guild.id==guild.id and channel.topic==row['notebook_marker']
                      and config is not None and (not config['senior_role_id'] or senior is not None))
                if safe and row['notebook_state']=='archived':
                    owner=discord.Object(id=int(uid))
                    expected=private_notebook_overwrites(guild,owner,managers,senior)
                    expected[owner].view_channel=False;expected[owner].send_messages=False
                    safe=channel.name.startswith('archived-') and overwrite_fingerprint(channel.overwrites)==overwrite_fingerprint(expected)
                elif safe:
                    member=await guild.fetch_member(int(uid))
                    safe=notebook_is_private(guild,channel,member,managers,senior)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):safe=False
            if not safe:await self.privacy_issue(gid,uid,'notebook',row['notebook_id'],'Staff notebook privacy could not be verified; inspect immediately and resolve. No permissions were changed.',row['notebook_state'])

    async def deliver_events(self,guild):
        gid=str(guild.id);settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
        cursor=self.event_cursors.get(gid,0)
        rows=await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE guild_id=? AND delivery='pending' AND id>? ORDER BY id LIMIT 30",(gid,cursor))
        if not rows and cursor:
            self.event_cursors[gid]=0
            rows=await self.db.fetchall("SELECT * FROM staff_onboarding_events WHERE guild_id=? AND delivery='pending' AND id>0 ORDER BY id LIMIT 30",(gid,))
        cfg=await load_config(self.db,gid)
        for row in rows:
            self.event_cursors[gid]=row['id']
            if row['kind']=='welcome':
                if not settings['announcements_enabled'] or row['destination_id']!=settings['announcement_channel_id']:continue
                channel=guild.get_channel(int(row['destination_id']))
                if not isinstance(channel,discord.TextChannel) or not guild.me:continue
                perms=channel.permissions_for(guild.me)
                if not (perms.view_channel and perms.send_messages):continue
                member=guild.get_member(int(row['user_id']));role=guild.get_role(int(row['role_id']))
                if not member or not role or role not in member.roles:continue
                role_cfg=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,row['role_id']))
                if not role_cfg:continue
                text=f"🎉 New Staff Member! <@{member.id}> has joined the team as {role_cfg['emoji']} {role.name}. Please welcome them!\nStaff onboarding event #{row['id']}"
                allowed=discord.AllowedMentions(everyone=False,roles=False,users=[member],replied_user=False)
            else:
                if not settings['audit_channel_id'] or row['destination_id']!=settings['audit_channel_id']:continue
                channel=guild.get_channel(int(row['destination_id']))
                if not await safe_review_channel(guild,channel,cfg):continue
                text=f"Staff onboarding event #{row['id']}: {row['kind']} · member <@{row['user_id']}>."
                allowed=discord.AllowedMentions.none()
            if not await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='sending' WHERE id=? AND delivery='pending'",(row['id'],)):continue
            try:
                msg=await channel.send(text,allowed_mentions=allowed)
                await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='sent',message_id=? WHERE id=? AND delivery='sending'",(str(msg.id),row['id']))
            except Exception:
                await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='uncertain' WHERE id=? AND delivery='sending'",(row['id'],))
                log.exception('Staff onboarding event %s delivery uncertain',row['id'])

    async def activate_next_trigger(self,gid,uid,member):
        """Activate one durable per-role prompt without replacing uncertain work."""
        held={str(role.id) for role in member.roles}
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid)).fetchone()
                if not row or row['trigger_role_id'] or row['status'] not in ('pending','baseline','completed','declined') or row['panel_state'] in ('uncertain','sending') or row['thread_state'] in ('uncertain','creating') or (row['status']=='pending' and row['panel_state']=='sent'):
                    c.rollback();return
                candidates=c.execute("SELECT role_id FROM staff_onboarding_role_triggers WHERE guild_id=? AND user_id=? AND state='queued' ORDER BY created_at,role_id",(gid,uid)).fetchall()
                selected=next((r['role_id'] for r in candidates if r['role_id'] in held),None)
                if not selected:c.rollback();return
                stamp=now_epoch()
                c.execute("UPDATE staff_onboarding_role_triggers SET state='active',updated_at=? WHERE guild_id=? AND user_id=? AND role_id=? AND state='queued'",(stamp,gid,uid,selected))
                c.execute("UPDATE staff_onboarding_members SET trigger_role_id=?,status='pending',panel_state='none',panel_message_id=NULL,panel_channel_id=NULL,last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=?",(selected,stamp,gid,uid))
                c.execute("INSERT INTO staff_onboarding_events(guild_id,user_id,role_id,kind,created_at) VALUES(?,?,?,'role_prompt_started',?)",(gid,uid,selected,stamp))
                c.commit()
            except Exception:c.rollback();raise

    async def process_member(self,guild,uid):
        """Advance a single member; caller holds the member lock."""
        gid=str(guild.id);uid=str(uid)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
        settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
        if not row or not settings or not settings['enabled']:return
        if row['status']=='removed':
            await self.archive_removed(guild,row,settings);return
        if row['status'] not in ('pending','accepted','completed','baseline','declined'):return
        try:member=await guild.fetch_member(int(uid))
        except (discord.HTTPException,aiohttp.ClientError,asyncio.TimeoutError):
            # Discord transport timeouts/connector errors are transient, not a
            # failed onboarding state. Leave the durable work pending for the
            # next reconciliation pass instead of bubbling an error each cycle.
            await self.update(gid,uid,last_error='Cannot fetch current staff member due to a temporary Discord connection error; will retry');return
        configs=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
        selected=choose_staff_role(member,configs)
        if not selected or selected['role_id']!=row['role_id']:
            return  # Role changed; reconciliation must first record it.
        if settings['panel_mode']=='shared':
            await self.activate_next_trigger(gid,uid,member)
            row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
        if row['status']=='pending':
            await self.ensure_panel(guild,member,row,settings);return
        if row['status'] in ('accepted','completed'):
            await self.ensure_notebook(guild,member,row,selected,settings)

    async def private_thread_verified(self,guild,thread,parent,uid,marker):
        if (not guild.chunked or not isinstance(thread,discord.Thread) or not thread.is_private()
            or thread.invitable is not False or thread.owner_id!=self.bot.user.id or thread.parent_id!=parent.id or thread.name!=marker):return False
        cfg=await load_config(self.db,str(guild.id))
        managers=sensitive_manager_roles(guild,cfg)
        if not private_thread_parent_safe(guild,parent,managers):return False
        try:members=await thread.fetch_members()
        except discord.HTTPException:return False
        if int(uid) not in {item.id for item in members}:return False
        for item in members:
            if item.id in (self.bot.user.id,int(uid)):continue
            other=guild.get_member(item.id) if item.id is not None else None
            if not other or not sensitive_manager(other,cfg):return False
        return True

    async def ensure_panel(self,guild,member,row,settings):
        gid,uid=str(guild.id),str(member.id)
        if row['panel_state']=='sent' and row['panel_message_id']:return
        if row['panel_state'] in ('uncertain','sending') or row['thread_state'] in ('uncertain','creating'):return
        if settings['panel_mode']=='shared':
            return await self.ensure_shared_panel(guild,member,row,settings)
        parent=guild.get_channel(int(settings['panel_channel_id'])) if settings['panel_channel_id'] else None
        if not isinstance(parent,discord.TextChannel) or not guild.me:
            await self.update(gid,uid,last_error='Private onboarding parent channel or bot member unavailable');return
        mine=parent.permissions_for(guild.me);owner=parent.permissions_for(member)
        if not (mine.view_channel and mine.send_messages and mine.embed_links and mine.send_messages_in_threads and mine.create_private_threads and mine.manage_threads and owner.view_channel and owner.read_message_history):
            await self.update(gid,uid,last_error='Private thread permissions missing (View Channel, Send Messages, Embed Links, Send Messages in Threads, Create Private Threads, Manage Threads) or staff parent-channel access missing');return
        cfg=await load_config(self.db,gid)
        managers=sensitive_manager_roles(guild,cfg)
        if not managers or any(not (parent.permissions_for(role).view_channel and parent.permissions_for(role).manage_threads) for role in managers):
            await self.update(gid,uid,last_error='Manager roles need View Channel and Manage Threads on the onboarding parent');return
        if not private_thread_parent_safe(guild,parent,managers):
            await self.update(gid,uid,last_error='Private threads are unsafe: a non-manager may have Manage Threads on the parent, or member verification is incomplete');return
        if row['thread_id']:
            try:thread=await guild.fetch_channel(int(row['thread_id']))
            except discord.HTTPException:
                await self.update(gid,uid,last_error='Cannot fetch private onboarding thread; manager review required');return
            if not isinstance(thread,discord.Thread) or thread.guild.id!=guild.id or thread.parent_id!=parent.id or not thread.is_private() or thread.owner_id!=self.bot.user.id or thread.name!=row['thread_marker']:
                await self.update(gid,uid,thread_state='uncertain',last_error='Stored onboarding thread no longer matches its private marker');return
        else:
            if row['thread_state'] in ('creating','uncertain'):return
            marker=row['thread_marker'] or f'onboarding-{uid}-{secrets.token_hex(6)}'
            await self.update(gid,uid,thread_marker=marker,thread_state='creating',last_error=None)
            try:thread=await parent.create_thread(name=marker,type=discord.ChannelType.private_thread,invitable=False,auto_archive_duration=1440,reason='Private staff onboarding')
            except Exception:
                await self.update(gid,uid,thread_state='uncertain',last_error='Thread creation unconfirmed; inspect before resolving')
                return
            await self.update(gid,uid,thread_id=str(thread.id),thread_state='ready')
            await self.event(gid,'thread_created',uid=uid,detail=str(thread.id))
        try:
            if thread.archived:await thread.edit(archived=False,reason='Restart staff onboarding')
            await thread.add_user(member)
        except discord.HTTPException:
            await self.update(gid,uid,last_error='Cannot add staff member to private onboarding thread; will retry');return
        if not await self.private_thread_verified(guild,thread,parent,uid,row['thread_marker'] or thread.name):
            await self.update(gid,uid,thread_state='uncertain',last_error='Cannot verify private onboarding thread participants; no panel sent');return
        await self.update(gid,uid,thread_state='ready',last_error=None)
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
        if row['panel_state']=='sent' and row['panel_message_id']:return
        if row['panel_state']!='none':return
        await self.update(gid,uid,thread_state='ready',panel_state='sending',panel_channel_id=None,last_error=None)
        embed=discord.Embed(title=settings['panel_title'],description=settings['panel_description'],color=0x5865f2)
        embed.set_footer(text=f'Staff onboarding panel {gid}:{uid}')
        view=OnboardingView(self.bot,gid,uid)
        try:
            message=await thread.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
            await self.update(gid,uid,panel_state='sent',panel_message_id=str(message.id))
            self.bot.add_view(view,message_id=message.id)
        except Exception:
            await self.update(gid,uid,panel_state='uncertain',last_error='Panel delivery unconfirmed; inspect the private thread')

    async def ensure_shared_panel(self,guild,member,row,settings):
        """Post one member-specific consent panel; notebooks remain private.

        Reserve before the external call. A failed or interrupted send is
        uncertain, never blindly retried. The channel ID is stored with the
        message so a later setting change cannot make an old panel valid elsewhere.
        """
        gid,uid=str(guild.id),str(member.id)
        channel=guild.get_channel(int(settings['panel_channel_id'])) if settings['panel_channel_id'] else None
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or not guild.me:
            await self.update(gid,uid,last_error='Shared onboarding channel or bot member unavailable');return
        mine=channel.permissions_for(guild.me);owner=channel.permissions_for(member)
        if not all(getattr(mine,p,False) for p in ('view_channel','send_messages','embed_links','read_message_history')) or not all(getattr(owner,p,False) for p in ('view_channel','read_message_history')):
            await self.update(gid,uid,last_error='Shared panel requires bot View Channel, Send Messages, Embed Links and Read History, and staff View Channel and Read History');return
        if row['panel_state']!='none':return
        await self.update(gid,uid,panel_state='sending',panel_channel_id=str(channel.id),last_error=None)
        embed=discord.Embed(title=settings['panel_title'],description=settings['panel_description'],color=0x5865f2)
        role_id=row['trigger_role_id']
        marker=f'Staff onboarding panel {gid}:{uid}'+(f':{role_id}' if role_id else '')
        embed.set_footer(text=marker)
        view=OnboardingView(self.bot,gid,uid)
        try:
            message=await channel.send(content=f'For <@{uid}>'+ (f' · Role <@&{role_id}>' if role_id else ''),embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
            await self.update(gid,uid,panel_state='sent',panel_message_id=str(message.id))
            self.bot.add_view(view,message_id=message.id)
        except Exception:
            await self.update(gid,uid,panel_state='uncertain',last_error='Shared panel delivery unconfirmed; inspect the configured channel before resolving')

    async def notebook_overwrites(self,guild,member,config):
        cfg=await load_config(self.db,str(guild.id))
        managers=sensitive_manager_roles(guild,cfg)
        senior=guild.get_role(int(config['senior_role_id'])) if config['senior_role_id'] else None
        if config['senior_role_id'] and not senior:raise ValueError('Configured senior role no longer exists')
        return private_notebook_overwrites(guild,member,managers,senior)

    async def ensure_notebook(self,guild,member,row,config,settings):
        gid,uid=str(guild.id),str(member.id)
        if row['notebook_state']=='uncertain' or row['resources_state']=='uncertain':return
        if not guild.chunked:
            try:await guild.chunk(cache=True)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
                await self.update(gid,uid,last_error='Cannot verify guild members for notebook privacy');return
        if not guild.chunked:
            await self.update(gid,uid,last_error='Cannot verify guild members for notebook privacy');return
        category=guild.get_channel(int(config['notebook_category_id']))
        if not isinstance(category,discord.CategoryChannel) or category.guild.id!=guild.id or not guild.me:
            await self.update(gid,uid,last_error='Notebook category or bot member unavailable');return
        role=guild.get_role(int(config['role_id']))
        if not role:return
        try:
            overwrites=await self.notebook_overwrites(guild,member,config)
            name=notebook_name(config['notebook_template'],config['emoji'],member.name,member.id,role.name)
        except ValueError as exc:
            await self.update(gid,uid,last_error=str(exc));return
        if row['notebook_id']:
            try:channel=await guild.fetch_channel(int(row['notebook_id']))
            except discord.HTTPException:
                await self.update(gid,uid,last_error='Cannot fetch notebook; no replacement was created');return
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or channel.topic!=row['notebook_marker']:
                await self.update(gid,uid,notebook_state='uncertain',last_error='Stored notebook marker no longer matches; no changes made');return
            if row['notebook_state']=='dirty':
                await self.update(gid,uid,notebook_state='editing',last_error=None)
                try:
                    await channel.edit(name=name,category=category,overwrites=overwrites,reason='Staff role or onboarding configuration changed')
                    channel=await guild.fetch_channel(channel.id)
                except Exception:
                    await self.update(gid,uid,notebook_state='uncertain',last_error='Notebook permission update unconfirmed; inspect channel before resolving');return
                await self.update(gid,uid,notebook_state='ready')
                await self.event(gid,'notebook_updated',uid=uid,role_id=role.id,detail=str(channel.id))
        else:
            if row['notebook_state'] not in ('none',):return
            marker=row['notebook_marker'] or f'staff-notebook:{gid}:{uid}:{secrets.token_hex(10)}'
            await self.update(gid,uid,notebook_marker=marker,notebook_state='creating',last_error=None)
            try:channel=await guild.create_text_channel(name=name,category=category,topic=marker,overwrites=overwrites,reason='Private staff onboarding notebook')
            except Exception:
                await self.update(gid,uid,notebook_state='uncertain',last_error='Notebook creation unconfirmed; inspect before resolving')
                return
            await self.update(gid,uid,notebook_id=str(channel.id),notebook_state='ready')
            await self.event(gid,'notebook_created',uid=uid,role_id=role.id,detail=str(channel.id))
        cfg=await load_config(self.db,gid)
        managers=sensitive_manager_roles(guild,cfg)
        senior=guild.get_role(int(config['senior_role_id'])) if config['senior_role_id'] else None
        if not notebook_is_private(guild,channel,member,managers,senior):
            await self.update(gid,uid,notebook_state='uncertain',last_error='Cannot verify private notebook access; no resources sent');return
        row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
        embed=notebook_welcome_embed(guild.name,uid,settings['guide_channel_id']);embed.set_footer(text=f'Staff onboarding resources {gid}:{uid}:{config["role_id"]}')
        if row['resources_state']=='sent' and row['resources_message_id']:
            await self.maybe_complete(guild,uid)
            return
        if row['resources_state'] not in ('none','dirty','parts'):return
        if row['resources_state']!='parts':
            if row['resources_message_id']:
                try:message=await channel.fetch_message(int(row['resources_message_id']))
                except discord.HTTPException:
                    await self.update(gid,uid,last_error='Cannot fetch existing resource message; no duplicate was posted');return
                if str(message.author.id)!=str(self.bot.user.id):
                    await self.update(gid,uid,resources_state='uncertain',last_error='Stored resource message is not bot-owned');return
                await self.update(gid,uid,resources_state='editing',last_error=None)
                try:await message.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                except Exception:
                    await self.update(gid,uid,resources_state='uncertain',last_error='Resource update unconfirmed; inspect before resolving');return
            else:
                await self.update(gid,uid,resources_state='sending',last_error=None)
                try:message=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                except Exception:
                    await self.update(gid,uid,resources_state='uncertain',last_error='Resource delivery unconfirmed; inspect before resolving');return
            await self.update(gid,uid,resources_state='parts',resources_message_id=str(message.id),last_error=None)
        elif not row['resources_message_id']:
            await self.update(gid,uid,resources_state='uncertain',last_error='Resource summary ID is missing; inspect before resolving');return
        from cogs.onboarding_resource_delivery import deliver_parts
        async def verify_notebook():
            try:
                latest=await guild.fetch_channel(channel.id)
                fresh=await guild.fetch_member(member.id)
                current=await load_config(self.db,gid)
                current_managers=sensitive_manager_roles(guild,current)
                current_senior=guild.get_role(int(config['senior_role_id'])) if config['senior_role_id'] else None
                return (guild.chunked and isinstance(latest,discord.TextChannel) and latest.guild.id==guild.id
                    and latest.topic==row['notebook_marker'] and (not config['senior_role_id'] or current_senior is not None)
                    and notebook_is_private(guild,latest,fresh,current_managers,current_senior))
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):return False
        if not await deliver_parts(self,guild,member,channel,config,verify_notebook):return
        # Check the role text and commit completion atomically. An editor that
        # runs afterwards sees state=sent and will mark it dirty again.
        keys=('welcome','guide','rules','training','responsibilities','support')
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                latest=c.execute('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,config['role_id'])).fetchone()
                current=c.execute('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid)).fetchone()
                if not latest or not current or current['role_id']!=config['role_id'] or any(latest[k]!=config[k] for k in keys):
                    if current:c.execute("UPDATE staff_onboarding_members SET resources_state='dirty',status='accepted',last_error='Resources changed during delivery; update queued',updated_at=? WHERE guild_id=? AND user_id=?",(now_epoch(),gid,uid))
                else:
                    c.execute("UPDATE staff_onboarding_members SET resources_state='sent',status=CASE WHEN status='completed' THEN 'completed' ELSE 'accepted' END,last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=?",(now_epoch(),gid,uid))
                    c.execute("INSERT INTO staff_onboarding_events(guild_id,user_id,role_id,kind,created_at,detail) VALUES(?,?,?,'resources_delivered',?,?)",(gid,uid,config['role_id'],now_epoch(),current['resources_message_id']))
                c.commit()
            except Exception:c.rollback();raise
        await self.maybe_complete(guild,uid)

    async def archive_removed(self,guild,row,settings):
        gid,uid=str(guild.id),row['user_id']
        if row['thread_id'] and row['thread_state']=='ready':
            try:
                thread=await guild.fetch_channel(int(row['thread_id']))
                if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.name!=row['thread_marker'] or thread.owner_id!=self.bot.user.id:raise ValueError('Thread mismatch')
                await thread.remove_user(discord.Object(id=int(uid)))
                await self.update(gid,uid,thread_state='removed')
            except (discord.HTTPException,ValueError):
                await self.update(gid,uid,thread_state='uncertain',last_error='Could not confirm removal from private onboarding thread')
        if not settings['archive_on_remove'] or not row['notebook_id'] or row['notebook_state'] in ('archived','uncertain','archiving'):return
        try:channel=await guild.fetch_channel(int(row['notebook_id']))
        except discord.HTTPException:
            await self.update(gid,uid,last_error='Cannot inspect removed staff notebook; review access manually');return
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or channel.topic!=row['notebook_marker']:
            await self.update(gid,uid,notebook_state='uncertain',last_error='Removed staff notebook marker mismatch; review access manually');return
        # Rebuild from the trusted manager/senior configuration, never copy
        # potentially broadened ad-hoc overwrites into a supposedly private archive.
        owner=discord.Object(id=int(uid))
        old_event=await self.db.fetchone("SELECT role_id FROM staff_onboarding_events WHERE guild_id=? AND user_id=? AND kind='staff_removed' ORDER BY id DESC LIMIT 1",(gid,uid))
        config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,old_event['role_id'])) if old_event else None
        cfg=await load_config(self.db,gid);managers=sensitive_manager_roles(guild,cfg)
        senior=guild.get_role(int(config['senior_role_id'])) if config and config['senior_role_id'] else None
        if config and config['senior_role_id'] and not senior:
            await self.update(gid,uid,last_error='Configured senior role missing; review archive privacy manually');return
        try:
            overwrites=private_notebook_overwrites(guild,owner,managers,senior)
        except ValueError:
            await self.update(gid,uid,last_error='Cannot establish manager-only archive; review access manually');return
        overwrites[owner].view_channel=False;overwrites[owner].send_messages=False
        await self.update(gid,uid,notebook_state='archiving',last_error=None)
        try:
            await channel.edit(name=('archived-'+channel.name)[:100],overwrites=overwrites,reason='Staff roles removed')
            checked=await guild.fetch_channel(channel.id)
            if not isinstance(checked,discord.TextChannel) or checked.topic!=row['notebook_marker'] or overwrite_fingerprint(checked.overwrites)!=overwrite_fingerprint(overwrites):
                raise ValueError('Archive verification failed')
        except Exception:
            await self.update(gid,uid,notebook_state='uncertain',last_error='Notebook archive unconfirmed; review access manually');return
        await self.update(gid,uid,notebook_state='archived')
        await self.event(gid,'notebook_archived',uid=uid,detail=str(channel.id))

    async def decide(self,guild,user,channel_id,message_id,decision,*,actor_id=None):
        gid,uid=str(guild.id),str(user.id)
        actor_id=str(actor_id if actor_id is not None else user.id)
        async with self.member_lock(gid,uid):
            row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            setting=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
            if not row or not setting or not setting['enabled'] or row['status']!='pending' or row['panel_message_id']!=str(message_id) or row['panel_state']!='sent':
                return 'This panel is no longer active. Ask an administrator if you need onboarding restarted.'
            shared=bool(row['panel_channel_id'])
            if shared:
                if row['panel_channel_id']!=str(channel_id):return 'This panel is no longer active.'
                channel=guild.get_channel(int(channel_id))
                if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or not channel.permissions_for(user).view_channel:
                    return 'Cannot verify access to the onboarding channel. Ask a manager to review it.'
            elif row['thread_id']!=str(channel_id) or row['thread_state']!='ready':
                return 'This panel is no longer active. Ask an administrator if you need onboarding restarted.'
            roles=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
            chosen=choose_staff_role(user,roles)
            if not chosen or chosen['role_id']!=row['role_id']:return 'Your staff role changed. Please ask an administrator to review your onboarding.'
            if shared and row['trigger_role_id'] and row['trigger_role_id'] not in {str(r.id) for r in user.roles}:
                return 'You no longer hold the role for this panel. Ask a manager to review it.'
            if not shared:
                parent=guild.get_channel(int(setting['panel_channel_id'])) if setting['panel_channel_id'] else None
                try:thread=await guild.fetch_channel(int(channel_id))
                except discord.HTTPException:return 'Cannot verify the private onboarding thread; ask a manager to review it.'
                if not parent or not await self.private_thread_verified(guild,thread,parent,uid,row['thread_marker']):
                    await self.update(gid,uid,thread_state='uncertain',last_error='Cannot verify private onboarding thread participants')
                    return 'Cannot verify the private onboarding thread. Ask a manager to review it.'
            status='accepted' if decision=='yes' else 'declined'
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    location_check="panel_channel_id=?" if shared else "panel_channel_id IS NULL AND thread_id=? AND thread_state='ready'"
                    changed=c.execute(f"UPDATE staff_onboarding_members SET status=?,last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=? AND status='pending' AND {location_check} AND panel_message_id=? AND panel_state='sent'",(status,now_epoch(),gid,uid,str(channel_id),str(message_id))).rowcount
                    if not changed:c.rollback();return 'This panel is no longer active.'
                    if shared and row['trigger_role_id']:
                        c.execute("UPDATE staff_onboarding_role_triggers SET state=?,updated_at=? WHERE guild_id=? AND user_id=? AND role_id=? AND state='active'",('accepted' if decision=='yes' else 'declined',now_epoch(),gid,uid,row['trigger_role_id']))
                        c.execute('UPDATE staff_onboarding_members SET trigger_role_id=NULL WHERE guild_id=? AND user_id=?',(gid,uid))
                    c.execute("""INSERT INTO staff_onboarding_events(guild_id,user_id,actor_id,role_id,kind,created_at,delivery,destination_id)
                        VALUES(?,?,?,?,?,?,?,?)""",(gid,uid,actor_id,row['trigger_role_id'] or row['role_id'],'accepted' if decision=='yes' else 'declined',now_epoch(),'pending' if decision=='no' and setting['audit_channel_id'] else 'none',setting['audit_channel_id'] if decision=='no' else None))
                    c.commit()
                except Exception:c.rollback();raise
            if decision=='no':return 'Onboarding was declined for now. An administrator can restart it later.'
            await self.process_member(guild,uid)
            fresh=await self.db.fetchone('SELECT status,notebook_state,resources_state FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            if fresh['status']=='completed':
                if actor_id!=uid:return 'Onboarding is complete for this staff member: their private notebook is ready and any configured required checklist tasks are complete.'
                return 'Onboarding complete: your private notebook is ready and any configured required checklist tasks are complete.'
            if fresh['notebook_state']=='ready' and fresh['resources_state']=='sent':
                if actor_id!=uid:return 'This staff member’s private notebook is ready. They can complete any configured required checklist tasks using /onboarding progress.'
                return 'Your private notebook is ready. Complete any configured required checklist tasks using /onboarding progress.'
            return 'Onboarding accepted. Notebook setup is pending; an administrator can check its status.'

    async def admin(self,guild,member,action,actor_id):
        gid,uid=str(guild.id),str(member.id)
        async with self.member_lock(gid,uid):
            setting=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
            if not setting or not setting['enabled'] or not setting['baseline_ready']:
                return 'Enable onboarding and wait for the initial staff baseline first.'
            row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            try:fresh=await guild.fetch_member(member.id)
            except discord.HTTPException:return 'Cannot verify this server member; nothing changed.'
            roles=await self.db.fetchall('SELECT * FROM staff_onboarding_roles WHERE guild_id=?',(gid,))
            selected=choose_staff_role(fresh,roles)
            if not row:
                if action=='cancel' or not selected:return 'No onboarding record for a configured staff member.'
                await self.db.execute("INSERT INTO staff_onboarding_members(guild_id,user_id,role_id,status,updated_at) VALUES(?,?,?,'baseline',?)",(gid,uid,selected['role_id'],now_epoch()))
                row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            if action not in ('restart','approve','cancel'):return 'Unknown action.'
            if action!='cancel':
                if not selected or selected['role_id']!=row['role_id']:return 'Current staff role is not verified. Wait for role reconciliation or configure the role.'
                if any(row[k] in ('uncertain','creating','editing','sending','archiving') for k in ('thread_state','panel_state','notebook_state','resources_state')):
                    return 'An earlier Discord operation is unconfirmed. Resolve it before restarting or approving.'
            status={'restart':'pending','approve':'accepted','cancel':'cancelled'}[action]
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute('UPDATE staff_onboarding_members SET status=?,last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=?',(status,now_epoch(),gid,uid))
                    if row['trigger_role_id'] and action in ('approve','cancel'):
                        c.execute("UPDATE staff_onboarding_role_triggers SET state=?,updated_at=? WHERE guild_id=? AND user_id=? AND role_id=? AND state='active'",('accepted' if action=='approve' else 'cancelled',now_epoch(),gid,uid,row['trigger_role_id']))
                        c.execute('UPDATE staff_onboarding_members SET trigger_role_id=NULL WHERE guild_id=? AND user_id=?',(gid,uid))
                    c.execute("INSERT INTO staff_onboarding_events(guild_id,user_id,actor_id,role_id,kind,created_at) VALUES(?,?,?,?,?,?)",(gid,uid,str(actor_id),row['trigger_role_id'] or row['role_id'],'admin_'+action,now_epoch()))
                    c.commit()
                except Exception:c.rollback();raise
            if action=='cancel':return 'Onboarding cancelled. Existing notebook and messages were not deleted; review their permissions if needed.'
            await self.process_member(guild,uid)
            new=await self.db.fetchone('SELECT status,last_error FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            if action=='approve' and new['status']=='completed':return 'Approved. The private notebook and resources are ready.'
            return ('Restarted; the private consent panel will be prepared.' if action=='restart' else 'Approved; notebook and resource delivery are pending.')+(f" Review: {new['last_error']}" if new['last_error'] else '')

    async def resolve(self,guild,member,kind,object_id=None,confirm_missing=False):
        """Explicitly verify an ambiguous operation; never blindly create twice."""
        from core.channel_recovery import find_marked_channels
        gid,uid=str(guild.id),str(member.id)
        async with self.member_lock(gid,uid):
            row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            settings=await self.db.fetchone('SELECT * FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
            if not row or not settings:return 'No onboarding record found.'
            if kind not in ('thread','panel','notebook','resources'):return 'Unknown recovery type.'
            state_col={'thread':'thread_state','panel':'panel_state','notebook':'notebook_state','resources':'resources_state'}[kind]
            if row[state_col]!='uncertain':return 'This operation is not marked uncertain.'
            if object_id and confirm_missing:return 'Choose a found object ID or confirm missing, not both.'
            if not object_id and not confirm_missing:return 'Inspect Discord first; provide the found object ID or explicitly confirm it is missing.'
            try:
                if kind=='thread':
                    parent=guild.get_channel(int(settings['panel_channel_id'])) if settings['panel_channel_id'] else None
                    if not isinstance(parent,discord.TextChannel):return 'Onboarding parent channel unavailable; nothing changed.'
                    if confirm_missing:
                        if row['thread_id']:return 'A thread ID is already recorded. Verify that thread; do not recreate it.'
                        active=await guild.active_threads()
                        matches=[t for t in active if t.parent_id==parent.id and t.name==row['thread_marker']]
                        async for thread in parent.archived_threads(private=True,joined=False,limit=None):
                            if thread.name==row['thread_marker']:matches.append(thread)
                        if matches:return 'A matching thread exists. Inspect it and provide its ID; nothing was created.'
                        await self.update(gid,uid,thread_state='none',last_error=None)
                        return 'No matching active or archived private thread found. Creation can be retried; also check for any manually renamed thread.'
                    thread=await guild.fetch_channel(int(object_id))
                    if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.invitable is not False or thread.owner_id!=self.bot.user.id or thread.parent_id!=parent.id or thread.name!=row['thread_marker']:
                        return 'The thread does not match the bot-owned private marker; nothing changed.'
                    if not guild.chunked:return 'A complete member cache is needed to inspect thread membership.'
                    # Resolution must verify the same parent exposure as
                    # creation/monitoring, not just the participant list.
                    parent=await guild.fetch_channel(parent.id)
                    if not isinstance(parent,discord.TextChannel) or parent.guild.id!=guild.id:return 'Onboarding parent channel unavailable; nothing changed.'
                    cfg=await load_config(self.db,gid)
                    if not private_thread_parent_safe(guild,parent,sensitive_manager_roles(guild,cfg)):
                        return 'Private thread parent permissions cannot be verified; nothing changed.'
                    participants=await thread.fetch_members()
                    if row['status']!='removed' and not any(p.id==member.id for p in participants):
                        return 'The staff member is not in the private thread; nothing changed.'
                    for participant in participants:
                        pid=participant.id
                        if pid in (self.bot.user.id,member.id):continue
                        candidate=guild.get_member(pid)
                        if candidate is None or not sensitive_manager(candidate,cfg):return 'Thread has an unverified or non-manager participant. Nothing changed.'
                    if row['status']=='removed':
                        if any(p.id==member.id for p in participants):return 'The former staff member is still in the thread. Remove them and inspect it before resolving.'
                        await self.update(gid,uid,thread_id=str(thread.id),thread_state='removed',last_error=None)
                    else:await self.update(gid,uid,thread_id=str(thread.id),thread_state='ready',last_error=None)
                    return 'Private thread and participants verified.'
                if kind=='notebook':
                    if confirm_missing:
                        if row['notebook_id']:return 'A notebook ID is already recorded. Verify or repair that channel rather than creating another.'
                        matches=await find_marked_channels(guild,row['notebook_marker'])
                        if matches:return 'A matching notebook exists. Inspect it and provide its ID.'
                        await self.update(gid,uid,notebook_state='none',last_error=None)
                        return 'No marker-matching notebook was found. Creation can be retried; also check for manually renamed or unmarked channels.'
                    channel=await guild.fetch_channel(int(object_id))
                    if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or channel.topic!=row['notebook_marker']:
                        return 'The channel does not match the saved notebook marker.'
                    if row['status']=='removed':
                        old=await self.db.fetchone("SELECT role_id FROM staff_onboarding_events WHERE guild_id=? AND user_id=? AND kind='staff_removed' ORDER BY id DESC LIMIT 1",(gid,uid))
                        config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,old['role_id'])) if old else None
                        cfg=await load_config(self.db,gid);managers=sensitive_manager_roles(guild,cfg)
                        senior=guild.get_role(int(config['senior_role_id'])) if config and config['senior_role_id'] else None
                        if config and config['senior_role_id'] and not senior:return 'Configured senior role is missing.'
                        owner=discord.Object(id=member.id)
                        expected=private_notebook_overwrites(guild,owner,managers,senior)
                        expected[owner].view_channel=False;expected[owner].send_messages=False
                        if not channel.name.startswith('archived-') or overwrite_fingerprint(channel.overwrites)!=overwrite_fingerprint(expected):
                            return 'Archive name or private permissions differ from the expected layout. Repair and inspect them before resolving.'
                        await self.update(gid,uid,notebook_id=str(channel.id),notebook_state='archived',last_error=None)
                        return 'Archived notebook marker and restricted permissions verified.'
                    config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,row['role_id']))
                    if not config:return 'Current staff-role configuration is missing; nothing changed.'
                    fresh=await guild.fetch_member(member.id)
                    cfg=await load_config(self.db,gid);managers=sensitive_manager_roles(guild,cfg)
                    senior=guild.get_role(int(config['senior_role_id'])) if config['senior_role_id'] else None
                    if config['senior_role_id'] and senior is None:return 'Configured senior role is missing.'
                    if not notebook_is_private(guild,channel,fresh,managers,senior):return 'Cannot verify private notebook access; nothing changed.'
                    expected=await self.notebook_overwrites(guild,fresh,config)
                    role=guild.get_role(int(config['role_id']))
                    if not role or channel.category_id!=int(config['notebook_category_id']) or channel.name!=notebook_name(config['notebook_template'],config['emoji'],fresh.name,fresh.id,role.name) or overwrite_fingerprint(channel.overwrites)!=overwrite_fingerprint(expected):
                        return 'Notebook category, name or overwrites differ from the configured safe layout. Repair and inspect them before resolving.'
                    await self.update(gid,uid,notebook_id=str(channel.id),notebook_state='ready',last_error=None)
                    return 'Notebook marker, layout and private permissions verified.'
                channel_id=(row['panel_channel_id'] or row['thread_id']) if kind=='panel' else row['notebook_id']
                if not channel_id:return 'Verify the corresponding panel channel, thread or notebook first.'
                channel=await guild.fetch_channel(int(channel_id))
                if kind=='panel':
                    if row['panel_channel_id']:
                        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or not guild.me or not channel.permissions_for(guild.me).read_message_history:return 'Cannot verify shared channel or message history.'
                    else:
                        parent=guild.get_channel(int(settings['panel_channel_id'])) if settings['panel_channel_id'] else None
                        if not parent or not await self.private_thread_verified(guild,channel,parent,uid,row['thread_marker']):return 'The private thread or its participants cannot be verified.'
                    marker=f'Staff onboarding panel {gid}:{uid}'+(f":{row['trigger_role_id']}" if row['panel_channel_id'] and row['trigger_role_id'] else '')
                else:
                    if not isinstance(channel,discord.TextChannel) or channel.topic!=row['notebook_marker'] or row['notebook_state']!='ready':return 'Verify the private notebook before resolving resources.'
                    config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,row['role_id']))
                    if not config:return 'Staff-role configuration unavailable.'
                    cfg=await load_config(self.db,gid);managers=sensitive_manager_roles(guild,cfg)
                    senior=guild.get_role(int(config['senior_role_id'])) if config['senior_role_id'] else None
                    fresh=await guild.fetch_member(member.id)
                    if (config['senior_role_id'] and senior is None) or not notebook_is_private(guild,channel,fresh,managers,senior):return 'Cannot verify notebook privacy; nothing changed.'
                    marker=f'Staff onboarding resources {gid}:{uid}:'
                if kind=='resources' and await self.db.fetchone("SELECT 1 FROM staff_onboarding_resource_parts WHERE guild_id=? AND user_id=? AND state IN ('uncertain','sending','editing')",(gid,uid)):
                    return 'A resource part is uncertain. Resolve the part first; the summary alone cannot verify delivery.'
                if confirm_missing:
                    recorded=row['panel_message_id'] if kind=='panel' else row['resources_message_id']
                    if recorded:return 'A message ID is already recorded. Verify the original message; no replacement was posted.'
                    async for msg in channel.history(limit=None):
                        if str(msg.author.id)==str(self.bot.user.id) and any(e.footer and ((e.footer.text or '')==marker if kind=='panel' else (e.footer.text or '').startswith(marker)) for e in msg.embeds):
                            return 'A matching bot message exists. Inspect it and provide its ID.'
                    await self.update(gid,uid,**{state_col:'none','last_error':None})
                    return 'No matching bot message found in accessible history. Delivery may be retried after your inspection.'
                message=await channel.fetch_message(int(object_id))
                if str(message.author.id)!=str(self.bot.user.id) or not any(e.footer and ((e.footer.text or '')==marker if kind=='panel' else (e.footer.text or '').startswith(marker)) for e in message.embeds):return 'That message is not the expected bot-owned onboarding message.'
                if kind=='panel':
                    await self.update(gid,uid,panel_state='sent',panel_message_id=str(message.id),last_error=None)
                    self.bot.add_view(OnboardingView(self.bot,gid,uid),message_id=message.id)
                else:
                    config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,row['role_id']))
                    if not config:return 'Staff-role configuration unavailable.'
                    uncertain=await self.db.fetchone("SELECT 1 FROM staff_onboarding_resource_parts WHERE guild_id=? AND user_id=? AND state IN ('uncertain','sending','editing')",(gid,uid))
                    if uncertain:return 'A resource part is uncertain. Resolve the part first; the summary alone cannot verify delivery.'
                    settings=await self.db.fetchone('SELECT guide_channel_id FROM staff_onboarding_settings WHERE guild_id=?',(gid,))
                    expected=notebook_welcome_embed(guild.name,uid,settings['guide_channel_id'] if settings else None);expected.set_footer(text=f'Staff onboarding resources {gid}:{uid}:{config["role_id"]}')
                    if not message.embeds or message.embeds[0].to_dict()!=expected.to_dict():return 'The message does not match the currently configured resources. Inspect and update it first.'
                    from core.onboarding_resources import parts_for
                    parts=parts_for(config,gid,uid)
                    old=await self.db.fetchone('SELECT 1 FROM staff_onboarding_resource_parts WHERE guild_id=? AND user_id=?',(gid,uid))
                    await self.update(gid,uid,resources_state='parts' if parts or old else 'sent',resources_message_id=str(message.id),status='accepted' if parts or old else 'completed',last_error=None)
                return 'Original bot message verified and recorded.'
            except (discord.HTTPException,discord.ClientException,discord.InvalidData,ValueError,TypeError):
                return 'Could not completely verify Discord state. Nothing was recreated.'

    async def resolve_resource_part(self,guild,member,section,part,message_id=None,confirm_missing=False):
        """Resolve one ambiguous message only after complete history inspection."""
        from core.onboarding_resources import SECTIONS,marker,digest
        gid,uid=str(guild.id),str(member.id)
        if section not in {key for key,_ in SECTIONS} or part<1 or (bool(message_id)==bool(confirm_missing)):
            return 'Choose a valid section and part and provide either a message ID or confirm missing.'
        index=part-1
        async with self.member_lock(gid,uid):
            row=await self.db.fetchone('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
            item=await self.db.fetchone('SELECT * FROM staff_onboarding_resource_parts WHERE guild_id=? AND user_id=? AND section=? AND part=?',(gid,uid,section,index))
            if not row or not item or item['state']!='uncertain':return 'That resource part is not marked uncertain.'
            if row['status'] in ('removed','cancelled'):return 'This onboarding is inactive; do not resume delivery without manager review.'
            if not row['notebook_id'] or item['channel_id']!=row['notebook_id'] or row['notebook_state']!='ready':return 'Verify the original private notebook first.'
            config=await self.db.fetchone('SELECT * FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,row['role_id']))
            if not config:return 'Current role configuration unavailable.'
            try:
                channel=await guild.fetch_channel(int(item['channel_id']));fresh=await guild.fetch_member(int(uid))
                cfg=await load_config(self.db,gid);managers=sensitive_manager_roles(guild,cfg)
                senior=guild.get_role(int(config['senior_role_id'])) if config['senior_role_id'] else None
                if not guild.chunked or not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or channel.topic!=row['notebook_marker'] or (config['senior_role_id'] and not senior) or not notebook_is_private(guild,channel,fresh,managers,senior):return 'Cannot verify notebook privacy; nothing changed.'
                if not guild.me or not channel.permissions_for(guild.me).read_message_history:return 'The bot needs Read Message History to verify this part.'
                suffix='-# '+marker(gid,uid,section,index)
                if confirm_missing:
                    if item['message_id']:return 'A message ID is already recorded. Verify the existing message rather than creating another.'
                    async for msg in channel.history(limit=None):
                        if str(msg.author.id)==str(self.bot.user.id) and (msg.content or '').endswith(suffix):return 'A matching bot message exists; inspect it and provide its ID.'
                    await self.db.execute("UPDATE staff_onboarding_resource_parts SET state='new',content_hash=NULL WHERE guild_id=? AND user_id=? AND section=? AND part=?",(gid,uid,section,index))
                    result='No matching message was found in accessible history. Delivery can resume after your inspection.'
                else:
                    if item['message_id'] and item['message_id']!=str(message_id):return 'The provided ID differs from the recorded message.'
                    msg=await channel.fetch_message(int(message_id))
                    if str(msg.author.id)!=str(self.bot.user.id) or not (msg.content or '').endswith(suffix):return 'That is not the expected bot-owned resource part.'
                    await self.db.execute("UPDATE staff_onboarding_resource_parts SET state='sent',message_id=?,content_hash=? WHERE guild_id=? AND user_id=? AND section=? AND part=?",(str(msg.id),digest(msg.content),gid,uid,section,index))
                    result='Original resource part verified. Any needed update will resume.'
                remaining=await self.db.fetchone("SELECT 1 FROM staff_onboarding_resource_parts WHERE guild_id=? AND user_id=? AND state IN ('uncertain','sending','editing')",(gid,uid))
                if not remaining:await self.update(gid,uid,resources_state='parts',status='accepted',last_error=None)
                return result
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):
                return 'Could not completely verify Discord state. Nothing was recreated.'

    async def resolve_event(self,guild,event_id,message_id=None,confirm_missing=False):
        import re
        gid=str(guild.id)
        row=await self.db.fetchone("SELECT * FROM staff_onboarding_events WHERE guild_id=? AND id=? AND delivery='uncertain'",(gid,event_id))
        if not row:return 'No uncertain delivery with that ID.'
        if message_id and confirm_missing:return 'Choose a message ID or confirm missing, not both.'
        if not message_id and not confirm_missing:return 'Inspect the original destination and provide a message ID or confirm it is missing.'
        channel=guild.get_channel(int(row['destination_id'])) if row['destination_id'] else None
        if not isinstance(channel,discord.TextChannel):return 'Original destination is unavailable; nothing changed.'
        if row['kind']!='welcome' and not await safe_review_channel(guild,channel,await load_config(self.db,gid)):
            return 'Cannot verify the original manager-only channel; nothing changed.'
        marker=re.compile(r'Staff onboarding event #'+str(event_id)+r'(?!\d)')
        def matches(msg):return str(msg.author.id)==str(self.bot.user.id) and bool(marker.search(msg.content or ''))
        try:
            if message_id:
                msg=await channel.fetch_message(int(message_id))
                if not matches(msg):return 'Message does not match the original bot delivery.'
                await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='sent',message_id=? WHERE id=? AND guild_id=? AND delivery='uncertain'",(str(msg.id),event_id,gid))
                return 'Original message verified; no duplicate was sent.'
            async for msg in channel.history(limit=None):
                if matches(msg):return 'A matching message exists. Inspect it and provide its ID.'
            await self.db.execute_changed("UPDATE staff_onboarding_events SET delivery='pending' WHERE id=? AND guild_id=? AND delivery='uncertain'",(event_id,gid))
            return 'No matching message found in accessible history; the verified original destination may be retried. Check for edited or unmarked messages too.'
        except discord.HTTPException:return 'Could not verify the original destination or history; nothing was resent.'
