"""Reconcile opt-in LOA role and nickname markers, without exposing reasons."""
import asyncio
import datetime
import json
import logging
import time
import discord
from discord.ext import commands
from cogs.reaction_roles import DANGEROUS
from core.database import now_iso
from core.loa_state import ACTIVE_SQL, NICK_SQL

log=logging.getLogger('bot.loa.effects')
SUFFIX=' [LOA]'
PENDING_SUFFIX=' [PENDING]'
SUFFIXES=(SUFFIX,PENDING_SUFFIX)

def loa_nickname_policy(guild, member):
    """Return a useful reason when the bot cannot manage this member's nickname."""
    bot_member=getattr(guild,'me',None)
    if bot_member is None:
        # Lightweight test doubles and transient cache states may not expose guild.me;
        # let Discord's API be authoritative in that case.
        return None
    if not getattr(bot_member.guild_permissions,'manage_nicknames',False):
        return 'The bot is missing the Manage Nicknames server permission.'
    if getattr(guild,'owner_id',None)==getattr(member,'id',None):
        return 'Discord does not allow the bot to change the server owner’s nickname.'
    if getattr(member,'top_role',None) is not None and member.top_role >= bot_member.top_role:
        return 'The member has a role equal to or higher than the bot’s highest role; move the bot role above the member’s roles.'
    return None


def loa_role_policy(guild,role):
    """Validate an LOA role without disabling it for unrelated channel changes.

    Unlike reaction roles, an LOA role is assigned by the bot after manager
    approval.  Ordinary permission or channel-overwrite changes therefore do
    not invalidate it; only unsafe roles or a broken bot hierarchy do.
    Returns True when the role grants any server/channel permission.
    """
    if role is None or role == getattr(guild,'default_role',None) or getattr(role,'managed',False) or getattr(guild,'me',None) is None:
        raise ValueError('Choose an existing, unmanaged, non-default LOA role.')
    if not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role:
        raise ValueError('The bot needs the Manage Roles permission, and its highest role must be above the configured LOA role.')
    if any(getattr(role.permissions,key,False) for key in DANGEROUS):
        raise ValueError('The LOA role cannot grant administrative, moderation or role-management powers.')
    privileged=bool(getattr(role.permissions,'value',0))
    for channel in getattr(guild,'channels',[]) or []:
        try: allow,deny=channel.overwrites_for(role).pair()
        except Exception: continue
        if any(getattr(allow,key,False) for key in DANGEROUS):
            raise ValueError('A channel overwrite grants the LOA role sensitive management permissions.')
        if getattr(allow,'value',0): privileged=True
    return privileged

class LOAEffects(commands.Cog):
    def __init__(self,bot):self.bot=bot;self.db=bot.db;self.task=None;self.notified={};self._lock=asyncio.Lock()
    async def cog_load(self):self.task=asyncio.create_task(self.loop())
    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
    async def loop(self):
        await self.bot.wait_until_ready()
        first=True
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    await self.reconcile(recover=first)
                    if first: log.info('LOA recovery check completed; open LOA state is stored in the database and was reconciled.')
                    first=False
                await asyncio.sleep(60)
            except asyncio.CancelledError:return
            except Exception:
                log.exception('LOA automation reconciliation failed');await asyncio.sleep(60)
    async def warn(self,guild,uid,issue):
        key=(guild.id,uid,issue);now=time.monotonic()
        if self.notified.get(key,0)>now:return
        group=self.bot.tree.get_command('loa')
        if group is None:return
        channel=await group.cfg_channel(guild)
        if channel is None:return
        try:
            await channel.send(embed=discord.Embed(title='LOA automation needs attention',description=f'<@{uid}> · {issue}. Use /loa automation for details.'),allowed_mentions=discord.AllowedMentions.none())
            self.notified[key]=now+3600
        except discord.HTTPException:log.warning('LOA automation warning could not be delivered')
    async def update(self,gid,uid,**changes):
        allowed={'role_state','nick_state','base_nick','last_error'}
        if not set(changes)<=allowed:raise ValueError('Invalid effect field')
        cols=', '.join(f'{k}=?' for k in changes)
        await self.db.execute(f'UPDATE loa_effects SET {cols} WHERE guild_id=? AND user_id=?',(*changes.values(),gid,uid))
    async def reconcile(self,today=None,recover=False):
        if today is None:today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        async with self._lock:
            # End dates are inclusive UTC; pending extensions remain reviewable after the original end.
            await self.db.execute_changed("""UPDATE loa_applications SET status='ended',end_cause='duration',ended_at=?
                WHERE status IN ('approved','cancellation_requested') AND reviewed_at IS NOT NULL AND end_date<?""", (now_iso(),today))
            people=await self.db.fetchall("SELECT guild_id,user_id FROM loa_applications WHERE "+NICK_SQL+" UNION SELECT guild_id,user_id FROM loa_effects UNION SELECT guild_id,user_id FROM loa_pending_effects",(today,))
            for person in people:
                guild=self.bot.get_guild(int(person['guild_id']))
                if not guild:continue
                try:await self.reconcile_person(guild,person['user_id'],today,recover=recover)
                except Exception:log.exception('Could not reconcile an LOA marker; will retry')
            group=self.bot.tree.get_command('loa')
            if group is not None and hasattr(group,'deliver_pending_reviews'):
                await group.deliver_pending_reviews()
            if group is not None and hasattr(group,'deliver_pending_decisions'):
                await group.deliver_pending_decisions()
            await self.deliver_end_notices()
            await self.deliver_duplicate_dms()
            if group is not None and hasattr(group,'refresh_public_lists'):
                await group.refresh_public_lists(force=recover)
    async def deliver_duplicate_dms(self):
        group=self.bot.tree.get_command('loa')
        if group is None:return
        rows=await self.db.fetchall("SELECT * FROM loa_applications WHERE end_cause='duplicate' AND duplicate_dm_sent_at IS NULL")
        for row in rows:
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None:continue
            try:
                if await group.notify(guild,row['user_id'],f"Duplicate LOA #{row['id']} was ended because only one open LOA is allowed. The newest record was kept for normal processing. Use /loa status to check."):
                    await self.db.execute_changed('UPDATE loa_applications SET duplicate_dm_sent_at=? WHERE id=? AND duplicate_dm_sent_at IS NULL',(now_iso(),row['id']))
            except Exception:log.exception('Could not DM duplicate LOA update; will retry')
    async def deliver_end_notices(self):
        group=self.bot.tree.get_command('loa')
        if group is None:return
        rows=await self.db.fetchall("SELECT * FROM loa_applications WHERE status='ended' AND end_cause IS NOT NULL AND end_notice_sent_at IS NULL ORDER BY id")
        for row in rows:
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None:continue
            try:
                await group.update_review_message(guild,row)
                if await group.send_decision(guild,row):
                    await self.db.execute_changed("UPDATE loa_applications SET end_notice_sent_at=? WHERE id=? AND status='ended' AND end_notice_sent_at IS NULL",(now_iso(),row['id']))
            except Exception:
                log.exception('LOA end notice could not be delivered; will retry')
    async def reconcile_pending_role(self,guild,member,gid,uid,active,effect):
        config=await self.db.fetchone('SELECT role_id FROM loa_pending_role_config WHERE guild_id=?',(gid,))
        if active and effect is None:
            await self.db.execute('INSERT OR IGNORE INTO loa_pending_effects(guild_id,user_id,role_id) VALUES(?,?,?)',(gid,uid,config['role_id'] if config else '0'))
            effect=await self.db.fetchone('SELECT * FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        if effect is None:return
        if active and effect['role_id']=='0' and config:
            await self.db.execute('UPDATE loa_pending_effects SET role_id=? WHERE guild_id=? AND user_id=?',(config['role_id'],gid,uid))
            effect=await self.db.fetchone('SELECT * FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        role=guild.get_role(int(effect['role_id'])) if str(effect['role_id']).isdigit() else None
        issue=None;state=effect['role_state']
        if active:
            if not config: issue='No pending-extension role configured; use /loa pending-role'
            elif role is None or str(role.id)!=config['role_id']: issue='Pending-extension role is missing or changed; check /loa pending-role'
            else:
                try:loa_role_policy(guild,role)
                except ValueError:issue='Pending-extension role is unsafe or above the bot; check role permissions and hierarchy'
                else:
                    if role in member.roles:
                        if state!='owned':
                            state='owned';await self.db.execute("UPDATE loa_pending_effects SET role_state='owned' WHERE guild_id=? AND user_id=?",(gid,uid))
                    else:
                        await self.db.execute("UPDATE loa_pending_effects SET role_state='pending' WHERE guild_id=? AND user_id=?",(gid,uid))
                        confirmed=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND status='extension_requested' AND reviewed_at IS NOT NULL",(gid,uid))
                        if not confirmed:return
                        try:
                            await member.add_roles(role,reason='LOA extension awaiting review')
                            state='owned';await self.db.execute("UPDATE loa_pending_effects SET role_state='owned' WHERE guild_id=? AND user_id=?",(gid,uid))
                        except discord.HTTPException:issue='Could not add pending-extension role; check Manage Roles and hierarchy'
        else:
            if role is not None and role in member.roles and state in ('new','owned','pending','uncertain','external'):
                try:await member.remove_roles(role,reason='LOA extension resolved or ended')
                except discord.HTTPException:issue='Could not remove pending-extension role; check Manage Roles and hierarchy'
            if not issue:
                await self.db.execute('DELETE FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid));return
        await self.db.execute('UPDATE loa_pending_effects SET last_error=? WHERE guild_id=? AND user_id=?',(issue,gid,uid))
        if issue:await self.warn(guild,uid,issue)

    async def reconcile_person(self,guild,uid,today,recover=False):
        gid=str(guild.id);uid=str(uid)
        role_active=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND "+ACTIVE_SQL+" LIMIT 1",(gid,uid,today,today))
        # Nickname marking begins as soon as an LOA is accepted, even if it starts later.
        extension=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND status='extension_requested' AND reviewed_at IS NOT NULL LIMIT 1",(gid,uid))
        nick_active=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND "+NICK_SQL+" LIMIT 1",(gid,uid,today))
        config=await self.db.fetchone('SELECT * FROM loa_role_config WHERE guild_id=?',(gid,))
        effect=await self.db.fetchone('SELECT * FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        pending_effect=await self.db.fetchone('SELECT * FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        if not role_active and not nick_active and not effect and not pending_effect:return
        if not effect:
            await self.db.execute('INSERT OR IGNORE INTO loa_effects(guild_id,user_id,role_id) VALUES(?,?,?)',(gid,uid,config['role_id'] if config else '0'))
            effect=await self.db.fetchone('SELECT * FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid))
            if role_active and not config:await self.warn(guild,uid,'No LOA role configured')
        member=guild.get_member(int(uid))
        if member is None:
            try:member=await guild.fetch_member(int(uid))
            except discord.NotFound:
                if not role_active and not nick_active:
                    await self.db.execute('DELETE FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid))
                    await self.db.execute('DELETE FROM loa_pending_effects WHERE guild_id=? AND user_id=?',(gid,uid))
                else:await self.update(gid,uid,last_error='Member is not in server');await self.warn(guild,uid,'Member is not in server')
                return
            except discord.HTTPException:
                await self.update(gid,uid,last_error='Could not fetch member');await self.warn(guild,uid,'Could not fetch member');return
        if effect['role_id']=='0' and config and effect['role_state']=='new':
            await self.db.execute('UPDATE loa_effects SET role_id=? WHERE guild_id=? AND user_id=?',(config['role_id'],gid,uid))
            effect=await self.db.fetchone('SELECT * FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid))
        await self.reconcile_pending_role(guild,member,gid,uid,bool(extension),pending_effect)
        try: role=guild.get_role(int(effect['role_id']))
        except (TypeError,ValueError): role=None
        rs,ns=effect['role_state'],effect['nick_state']
        ending=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND status='ended' AND end_cause IS NOT NULL AND end_notice_sent_at IS NULL LIMIT 1",(gid,uid))
        issue=None
        if role_active:
            # A later accepted LOA may start after a previous role cleanup.
            if rs=='done':
                rs='new';await self.update(gid,uid,role_state=rs)
            if not config:
                issue='No LOA role configured'
            elif role is None:
                issue='Configured LOA role is missing'
            else:
                try:
                    loa_role_policy(guild,role)
                    if str(role.id)!=config['role_id']:raise ValueError('Configured LOA role changed')
                except ValueError as exc:issue=f'LOA role cannot be managed: {exc}'
                else:
                    has=role in member.roles
                    if rs=='pending' and has:
                        # Discord may have applied a request even if its response was lost.
                        rs='owned';await self.update(gid,uid,role_state=rs)
                    elif rs=='new' and has:
                        rs='external';await self.update(gid,uid,role_state=rs)
                    elif rs in ('new','pending','owned') and not has:
                        await self.update(gid,uid,role_state='pending')
                        confirmed=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND "+ACTIVE_SQL+" LIMIT 1",(gid,uid,today,today))
                        if not confirmed:return
                        try:
                            await member.add_roles(role,reason='Approved LOA reached start date')
                            rs='owned';await self.update(gid,uid,role_state=rs)
                        except discord.Forbidden:issue='Discord refused to add the LOA role. Check the bot’s Manage Roles permission and ensure its highest role is above the LOA role.'
                        except discord.HTTPException:issue='Discord could not add the LOA role (API/network error); it will retry automatically.'
        elif effect:
            # Recheck in case approval/date changed while this reconciliation was running.
            still_role=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND "+ACTIVE_SQL+" LIMIT 1",(gid,uid,today,today))
            if still_role:return
            if (ending or extension) and rs in ('pending','external','uncertain'):
                rs='owned';await self.update(gid,uid,role_state=rs)
            elif rs=='pending' and role is not None and role in member.roles:
                rs='uncertain';await self.update(gid,uid,role_state=rs)
            if rs=='owned':
                if role is None or role not in member.roles:rs='done';await self.update(gid,uid,role_state=rs)
                else:
                    try:await member.remove_roles(role,reason='LOA finished or ended');rs='done';await self.update(gid,uid,role_state=rs)
                    except discord.Forbidden:issue='Discord refused to remove the LOA role. Check the bot’s Manage Roles permission and role hierarchy.'
                    except discord.HTTPException:issue='Discord could not remove the LOA role (API/network error); it will retry automatically.'
        if nick_active:
            target=PENDING_SUFFIX if extension else SUFFIX
            if ns=='done':
                ns='new';await self.update(gid,uid,nick_state=ns)
            nick=member.nick;display=member.display_name
            current=nick or display
            current_suffix=next((suffix for suffix in SUFFIXES if current.endswith(suffix)),None)
            if ns=='pending' and current_suffix==target:
                ns='owned';await self.update(gid,uid,nick_state=ns)
            elif ns=='new' and current_suffix==target:
                ns='external';await self.update(gid,uid,nick_state=ns)
            elif ns in ('new','pending','owned','external') and current_suffix!=target:
                base=current[:-len(current_suffix)] if current_suffix else current
                tagged=base+target
                if len(tagged)>32:issue=issue or 'Nickname too long to add LOA or PENDING suffix without truncation'
                else:
                    try:saved=json.loads(effect['base_nick'] or '{}')
                    except (TypeError,ValueError):saved={}
                    if ns in ('new','external') or not saved:
                        saved={'nick':nick,'tagged':tagged}
                    elif saved.get('tagged')==current:
                        saved['tagged']=tagged
                    await self.update(gid,uid,nick_state='pending',base_nick=json.dumps(saved))
                    confirmed=await self.db.fetchone("SELECT status FROM loa_applications WHERE guild_id=? AND user_id=? AND "+NICK_SQL+" LIMIT 1",(gid,uid,today))
                    if not confirmed or (confirmed['status']=='extension_requested')!=bool(extension):return
                    nick_issue=loa_nickname_policy(guild,member)
                    if nick_issue:
                        issue=issue or nick_issue
                    else:
                        try:
                            await member.edit(nick=tagged,reason='LOA extension pending' if extension else 'LOA accepted')
                            ns='owned';await self.update(gid,uid,nick_state=ns)
                        except discord.Forbidden:
                            issue=issue or 'Discord refused to change the nickname. Check Manage Nicknames and ensure the bot’s highest role is above the member’s highest role.'
                        except discord.HTTPException:
                            issue=issue or 'Discord could not change the nickname (API/network error); it will retry automatically.'
                        except (ValueError,TypeError):
                            issue=issue or 'The nickname value was rejected; check the member’s current nickname and the 32-character Discord limit.'
        elif effect:
            still_nick=await self.db.fetchone("SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND "+NICK_SQL+" LIMIT 1",(gid,uid,today))
            if still_nick and not role_active:return
            if ending and ns in ('pending','external','uncertain'):
                ns='owned';await self.update(gid,uid,nick_state=ns)
            elif ns=='pending' and member.nick and any(member.nick.endswith(suffix) for suffix in SUFFIXES):
                ns='uncertain';await self.update(gid,uid,nick_state=ns)
            if ns=='owned':
                current=member.nick
                suffix=next((s for s in SUFFIXES if current and current.endswith(s)),None)
                if not suffix:ns='done';await self.update(gid,uid,nick_state=ns)
                else:
                    nick_issue=loa_nickname_policy(guild,member)
                    if nick_issue:
                        issue=issue or nick_issue
                    else:
                        try:
                            saved=json.loads(effect['base_nick'] or '{}')
                            desired=None if saved.get('nick') is None and current==saved.get('tagged') else (current[:-len(suffix)] or None)
                            await member.edit(nick=desired,reason='LOA finished or ended')
                            ns='done';await self.update(gid,uid,nick_state=ns)
                        except discord.Forbidden:
                            issue=issue or 'Discord refused to restore the nickname. Check Manage Nicknames and ensure the bot’s highest role is above the member’s highest role.'
                        except discord.HTTPException:
                            issue=issue or 'Discord could not restore the nickname (API/network error); it will retry automatically.'
                        except (ValueError,TypeError):
                            issue=issue or 'The nickname value was rejected; manual review is required.'
        if rs=='uncertain' or ns=='uncertain':issue=issue or 'An interrupted change requires manual review'
        if not role_active and not nick_active and rs in ('done','new','external','pending') and ns in ('done','new','external','pending') and not issue:
            await self.db.execute('DELETE FROM loa_effects WHERE guild_id=? AND user_id=?',(gid,uid));return
        await self.update(gid,uid,last_error=issue)
        if issue:await self.warn(guild,uid,issue)
