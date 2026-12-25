"""A dedicated, zero-permission role for real open giveaway winner tickets.

One bot process is required. A role that was already present is never removed
by this service. Interrupted role changes require an explicit manager decision.
Manual changes to a bot-owned role can be indistinguishable after downtime;
the configured role must be dedicated to this automation.
"""
import asyncio
import logging
import discord
from discord import app_commands
from discord.ext import commands
from core.database import now_epoch
from cogs.private_strikes import is_manager
from cogs.ticket_ping import safe_role

log=logging.getLogger('bot.active_winner_role')


def safe_active_role(guild,role):
    """A dedicated notification role must neither grant nor deny access."""
    if not safe_role(guild,role):return False
    return not any(any(part.value for part in channel.overwrites_for(role).pair()) for channel in guild.channels)


class ActiveWinnerRole(commands.Cog):
    def __init__(self,bot):
        self.bot,self.db=bot,bot.db
        self.locks={};self.task=None

    async def cog_load(self):
        # An API operation may have succeeded without its response being saved.
        await self.db.execute_changed("UPDATE active_winner_role_grants SET state='uncertain_add',updated_at=?,last_error='Interrupted add: manager review required' WHERE state='adding'",(now_epoch(),))
        await self.db.execute_changed("UPDATE active_winner_role_grants SET state='uncertain_remove',updated_at=?,last_error='Interrupted removal: manager review required' WHERE state='removing'",(now_epoch(),))
        self.task=asyncio.create_task(self.worker())

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass

    async def audit(self,gid,action,*,role_id=None,user_id=None,actor_id=None,detail=None):
        await self.db.execute('INSERT INTO active_winner_role_audit(guild_id,role_id,user_id,actor_id,action,at,detail) VALUES(?,?,?,?,?,?,?)',
            (str(gid),str(role_id) if role_id is not None else None,str(user_id) if user_id is not None else None,str(actor_id) if actor_id is not None else None,action,now_epoch(),detail))

    async def state(self,gid,uid,rid,state,error=None):
        await self.db.execute("""INSERT INTO active_winner_role_grants(guild_id,user_id,role_id,state,updated_at,last_error)
            VALUES(?,?,?,?,?,?) ON CONFLICT(guild_id,user_id,role_id) DO UPDATE SET
            state=excluded.state,updated_at=excluded.updated_at,last_error=excluded.last_error""",
            (str(gid),str(uid),str(rid),state,now_epoch(),error))

    async def eligible_users(self,gid):
        return {r['creator_id'] for r in await self.db.fetchall("""SELECT DISTINCT t.creator_id FROM tickets t
            WHERE t.guild_id=? AND t.status='open' AND t.ticket_type='winner' AND t.is_test=0 AND t.reopened_manager_only=0
            AND EXISTS (SELECT 1 FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                WHERE j.channel_id=t.channel_id AND j.winner_id=t.creator_id AND j.state='created' AND g.guild_id=t.guild_id)""",(str(gid),))}

    async def is_eligible(self,gid,uid):
        row=await self.db.fetchone("""SELECT 1 FROM tickets t WHERE t.guild_id=? AND t.creator_id=? AND t.status='open'
            AND t.ticket_type='winner' AND t.is_test=0 AND t.reopened_manager_only=0
            AND EXISTS (SELECT 1 FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                WHERE j.channel_id=t.channel_id AND j.winner_id=t.creator_id AND j.state='created' AND g.guild_id=t.guild_id) LIMIT 1""",(str(gid),str(uid)))
        return bool(row)

    @staticmethod
    def manageable(guild,role):
        return bool(role and role!=guild.default_role and not role.managed and guild.me
                    and guild.me.guild_permissions.manage_roles and role<guild.me.top_role)

    async def process_pair(self,guild,uid,rid):
        """Caller holds guild lock; serialize with ticket state changes for uid."""
        gid=str(guild.id);uid=str(uid);rid=str(rid)
        async with self.db.winner_role_lock(gid,uid):
            setting=await self.db.fetchone('SELECT * FROM active_winner_role_settings WHERE guild_id=?',(gid,))
            desired=bool(setting and setting['enabled'] and setting['role_id']==rid and await self.is_eligible(gid,uid))
            record=await self.db.fetchone('SELECT * FROM active_winner_role_grants WHERE guild_id=? AND user_id=? AND role_id=?',(gid,uid,rid))
            if not desired and not record:return
            state=record['state'] if record else None
            # No other reconciliation of this guild can be in flight while
            # this lock is held. If a post-API DB write failed, preserve the
            # ambiguity even without waiting for a process restart.
            if state in ('adding','removing'):
                uncertain='uncertain_add' if state=='adding' else 'uncertain_remove'
                await self.state(gid,uid,rid,uncertain,'Interrupted role change: manager review required')
                return
            if state in ('uncertain_add','uncertain_remove','uncertain_manual'):
                return
            # External grants are not ours to remove. With no desired ticket,
            # there is no reason to fetch the member or change their role.
            if not desired and state in ('external','released'):return
            role=guild.get_role(int(rid))
            if role is None:
                if record:await self.state(gid,uid,rid,state,'Role missing or unavailable; inspect configuration')
                return
            try:member=await guild.fetch_member(int(uid))
            except discord.NotFound:
                # The member is not in this guild; no role remains to remove.
                if record:await self.state(gid,uid,rid,'released','Member not in server')
                return
            except discord.HTTPException:
                if record:await self.state(gid,uid,rid,state,'Could not fetch member; will retry')
                return
            has=any(r.id==role.id for r in member.roles)
            if desired and state=='owned' and has and not safe_active_role(guild,role):
                # A formerly harmless role may have gained access. Remove only
                # confirmed bot-owned assignments when the hierarchy allows it.
                desired=False
            if desired:
                if state=='owned':
                    if not has:await self.state(gid,uid,rid,'uncertain_manual','Bot-owned role is now absent; inspect manual changes')
                    elif record['last_error']:await self.state(gid,uid,rid,'owned')
                    return
                if state=='external':
                    if not has:await self.state(gid,uid,rid,'uncertain_manual','Pre-existing role was removed; inspect manual changes')
                    return
                if has:
                    await self.state(gid,uid,rid,'external','Role already present; bot will not remove it')
                    return
                if not safe_active_role(guild,role):
                    await self.state(gid,uid,rid,'released','Role unsafe, missing Manage Roles, or above bot; no grant made')
                    return
                await self.state(gid,uid,rid,'adding')
                try:await member.add_roles(role,reason='Real winner ticket open')
                except Exception:
                    await self.state(gid,uid,rid,'uncertain_add','Role add not confirmed; manager review required')
                    log.exception('Active winner role add uncertain for guild %s member %s',gid,uid)
                    return
                await self.state(gid,uid,rid,'owned')
            elif state=='owned':
                if not has:
                    await self.state(gid,uid,rid,'released','Role already absent')
                    return
                if not self.manageable(guild,role):
                    await self.state(gid,uid,rid,'owned','Cannot remove role: check hierarchy and Manage Roles')
                    return
                await self.state(gid,uid,rid,'removing')
                try:await member.remove_roles(role,reason='No real winner tickets remain open')
                except Exception:
                    await self.state(gid,uid,rid,'uncertain_remove','Role removal not confirmed; manager review required')
                    log.exception('Active winner role removal uncertain for guild %s member %s',gid,uid)
                    return
                await self.state(gid,uid,rid,'released')

    async def reconcile_guild(self,guild):
        gid=str(guild.id)
        async with self.locks.setdefault(gid,asyncio.Lock()):
            setting=await self.db.fetchone('SELECT * FROM active_winner_role_settings WHERE guild_id=?',(gid,))
            pairs={(r['user_id'],r['role_id']) for r in await self.db.fetchall("SELECT user_id,role_id FROM active_winner_role_grants WHERE guild_id=? AND state NOT IN ('released','external')",(gid,))}
            if setting and setting['enabled'] and setting['role_id']:
                pairs.update((uid,setting['role_id']) for uid in await self.eligible_users(gid))
            for uid,rid in sorted(pairs):
                try:await self.process_pair(guild,uid,rid)
                except asyncio.CancelledError:raise
                except Exception:log.exception('Active winner role reconciliation failed for guild %s member %s',gid,uid)

    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    rows=await self.db.fetchall("""SELECT guild_id FROM active_winner_role_settings
                        UNION SELECT guild_id FROM active_winner_role_grants WHERE state NOT IN ('released','external')""")
                    for row in rows:
                        guild=self.bot.get_guild(int(row['guild_id']))
                        if guild:await self.reconcile_guild(guild)
            except asyncio.CancelledError:raise
            except Exception:log.exception('Active winner role worker failed')
            await asyncio.sleep(30)

    async def configure(self,guild,role,actor_id):
        gid=str(guild.id)
        async with self.locks.setdefault(gid,asyncio.Lock()):
            if not role or guild.get_role(role.id)!=role or not safe_active_role(guild,role):return 'Use a dedicated role in this server below the bot with no server permissions or channel permission overrides; the bot needs Manage Roles.'
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute("""INSERT INTO active_winner_role_settings(guild_id,role_id,enabled) VALUES(?,?,1)
                        ON CONFLICT(guild_id) DO UPDATE SET role_id=excluded.role_id,enabled=1""",(gid,str(role.id)))
                    c.execute("INSERT INTO active_winner_role_audit(guild_id,role_id,actor_id,action,at) VALUES(?,?,?,'configure',?)",(gid,str(role.id),str(actor_id),now_epoch()))
                    c.commit()
                except Exception:c.rollback();raise
        return 'Configured. Existing eligible open winner tickets will be reconciled. Use this role exclusively for this feature; existing assignments are treated as external and are not removed.'

    async def disable(self,guild,actor_id):
        gid=str(guild.id)
        async with self.locks.setdefault(gid,asyncio.Lock()):
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    old=c.execute('SELECT role_id FROM active_winner_role_settings WHERE guild_id=?',(gid,)).fetchone()
                    if not old:
                        c.rollback();return 'No Active Ticket role is configured.'
                    c.execute('UPDATE active_winner_role_settings SET enabled=0 WHERE guild_id=?',(gid,))
                    c.execute("INSERT INTO active_winner_role_audit(guild_id,role_id,actor_id,action,at) VALUES(?,?,?,'disable',?)",(gid,old['role_id'],str(actor_id),now_epoch()))
                    c.commit()
                except Exception:c.rollback();raise
        return 'Disabled. Confirmed bot-owned assignments will be removed when reconciled; external and uncertain assignments are left for review.'

    async def resolve(self,guild,member,role,choice,actor_id):
        gid=str(guild.id);uid=str(member.id);rid=str(role.id)
        async with self.locks.setdefault(gid,asyncio.Lock()):
            async with self.db.winner_role_lock(gid,uid):
                row=await self.db.fetchone('SELECT * FROM active_winner_role_grants WHERE guild_id=? AND user_id=? AND role_id=?',(gid,uid,rid))
                if not row or row['state'] not in ('uncertain_add','uncertain_remove','uncertain_manual'):
                    return 'No uncertain role change found for that member and role.'
                try:fresh=await guild.fetch_member(member.id)
                except discord.HTTPException:return 'Cannot verify the current member roles; nothing changed.'
                has=any(r.id==role.id for r in fresh.roles)
                if choice=='external':
                    if not has:return 'The member does not currently have that role. Use reset-absent instead.'
                    state='external';detail='Manager retained current assignment as external; bot will not remove it'
                elif choice=='adopt':
                    if not has:return 'The member does not currently have that role; cannot adopt it.'
                    state='owned';detail='Manager adopted current assignment; bot may remove it when no eligible ticket remains'
                elif choice=='reset-absent':
                    if has:return 'Role is still present. Inspect audit logs and choose external or explicitly adopt; nothing changed.'
                    state='released';detail='Manager verified role absent and reset uncertainty'
                else:return 'Unknown resolution; nothing changed.'
                async with self.db._lock:
                    c=self.db._conn
                    try:
                        c.execute('BEGIN IMMEDIATE')
                        changed=c.execute("""UPDATE active_winner_role_grants SET state=?,updated_at=?,last_error=?
                            WHERE guild_id=? AND user_id=? AND role_id=? AND state=?""",
                            (state,now_epoch(),detail,gid,uid,rid,row['state'])).rowcount
                        if changed!=1:
                            c.rollback();return 'Role state changed during review; nothing changed.'
                        c.execute("INSERT INTO active_winner_role_audit(guild_id,role_id,user_id,actor_id,action,at) VALUES(?,?,?,?,?,?)",
                            (gid,rid,uid,str(actor_id),'resolve:'+choice,now_epoch()))
                        c.commit()
                    except Exception:c.rollback();raise
                return detail+'.'


class ActiveWinnerRoleGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='active-ticket-role',description='Manage the real winner Active Ticket role')
        self.bot,self.db=bot,bot.db

    @app_commands.command(name='set',description='Configure a dedicated role for real winner tickets')
    @app_commands.describe(role='Dedicated role with no permissions or channel overrides',dedicated='Confirm nobody else manages this role')
    async def set(self,interaction:discord.Interaction,role:discord.Role,dedicated:bool):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure this.',ephemeral=True)
        if not dedicated:return await interaction.response.send_message('Use a dedicated role and confirm it is managed only by this feature.',ephemeral=True)
        result=await self.bot.get_cog('ActiveWinnerRole').configure(interaction.guild,role,interaction.user.id)
        await interaction.response.send_message(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='disable',description='Disable Active Ticket role automation')
    async def disable(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure this.',ephemeral=True)
        result=await self.bot.get_cog('ActiveWinnerRole').disable(interaction.guild,interaction.user.id)
        await interaction.response.send_message(result,ephemeral=True)

    @app_commands.command(name='status',description='Review role status and uncertain role changes')
    async def status(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect this.',ephemeral=True)
        gid=str(interaction.guild.id)
        settings=await self.db.fetchone('SELECT * FROM active_winner_role_settings WHERE guild_id=?',(gid,))
        if not settings:return await interaction.response.send_message('Active Ticket role is not configured.',ephemeral=True)
        counts=await self.db.fetchall('SELECT state,COUNT(*) n FROM active_winner_role_grants WHERE guild_id=? GROUP BY state ORDER BY state',(gid,))
        issues=await self.db.fetchall("SELECT user_id,role_id,state,last_error FROM active_winner_role_grants WHERE guild_id=? AND (state LIKE 'uncertain%' OR last_error IS NOT NULL) ORDER BY CASE WHEN state LIKE 'uncertain%' THEN 0 ELSE 1 END,updated_at LIMIT 15",(gid,))
        role=interaction.guild.get_role(int(settings['role_id'])) if settings['role_id'] else None
        text=f"Role: <@&{settings['role_id']}> · {'enabled' if settings['enabled'] else 'disabled'}\n"+', '.join(f"{r['state']}: {r['n']}" for r in counts)
        if settings['enabled'] and not safe_active_role(interaction.guild,role):text+='\nRole is missing, unsafe or not manageable: check permissions and role hierarchy.'
        if issues:text+='\nReview: '+'; '.join(f"member {r['user_id']}, role {r['role_id']}: {r['state']} ({r['last_error'] or 'review'})" for r in issues)
        await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve',description='Resolve an uncertain role change after inspecting audit logs')
    @app_commands.choices(choice=[app_commands.Choice(name='Keep as externally managed; never remove',value='external'),app_commands.Choice(name='Adopt; bot may remove when no tickets remain',value='adopt'),app_commands.Choice(name='Reset only if role currently absent',value='reset-absent')])
    async def resolve(self,interaction:discord.Interaction,member:discord.Member,role:discord.Role,choice:app_commands.Choice[str]):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve this.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('ActiveWinnerRole').resolve(interaction.guild,member,role,choice.value,interaction.user.id)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='remind',description='Post a reminder mentioning the configured Active Ticket role')
    @app_commands.describe(channel='Destination channel',message='Reminder text; does not start deadlines')
    async def remind(self,interaction:discord.Interaction,channel:discord.TextChannel,message:str='Please check your open winner ticket.'):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can send this reminder.',ephemeral=True)
        message=message.strip()
        if not 1<=len(message)<=1600:return await interaction.response.send_message('Use 1–1600 characters.',ephemeral=True)
        guild=interaction.guild
        if channel.guild.id!=guild.id or not guild.me:return await interaction.response.send_message('Choose a channel in this server and check bot access.',ephemeral=True)
        user_perms=channel.permissions_for(interaction.user);bot_perms=channel.permissions_for(guild.me)
        if not (user_perms.view_channel and user_perms.send_messages and bot_perms.view_channel and bot_perms.send_messages):return await interaction.response.send_message('You and the bot need permission to view and send in that channel.',ephemeral=True)
        service=self.bot.get_cog('ActiveWinnerRole');gid=str(guild.id)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with service.locks.setdefault(gid,asyncio.Lock()):
            setting=await self.db.fetchone('SELECT * FROM active_winner_role_settings WHERE guild_id=?',(gid,))
            role=guild.get_role(int(setting['role_id'])) if setting and setting['enabled'] and setting['role_id'] else None
            if not role or not safe_active_role(guild,role):return await interaction.followup.send('A safe Active Ticket role must be enabled first.',ephemeral=True)
            if not (role.mentionable or bot_perms.mention_everyone):return await interaction.followup.send('The role is not mentionable and the bot cannot mention all roles in that channel. No reminder was sent.',ephemeral=True)
            try:
                await channel.send(f'{role.mention} {message}\nThis reminder does not start a deadline.',allowed_mentions=discord.AllowedMentions(everyone=False,users=False,roles=[role],replied_user=False))
            except asyncio.CancelledError:raise
            except Exception:
                log.exception('Active Ticket reminder delivery unconfirmed in guild %s',gid)
                return await interaction.followup.send('Reminder delivery is unconfirmed. Inspect the channel before retrying.',ephemeral=True)
            try:await service.audit(gid,'reminder',role_id=role.id,actor_id=interaction.user.id,detail=str(channel.id))
            except Exception:
                log.exception('Active Ticket reminder was posted but audit recording failed in guild %s',gid)
                return await interaction.followup.send('Reminder was posted, but its audit record could not be saved. Do not repost; ask an administrator to inspect the logs.',ephemeral=True)
        await interaction.followup.send('Reminder posted. It does not start deadlines; role members may include externally assigned users.',ephemeral=True)
