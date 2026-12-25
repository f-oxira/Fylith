"""Persistent server-scoped staff strike records and audit delivery."""
from __future__ import annotations
import asyncio
import json
import logging
import re
import discord
from discord import app_commands
from discord.ext import commands
from core.checks import member_has_any_role
from core.config_store import load_config
from core.database import now_epoch
from core.management_checks import manager, target_is_staff, can_target, can_read_history

log=logging.getLogger('strikes')


def duration_seconds(value):
    value=value.strip().lower()
    if value in ('never','none'):return None
    m=re.fullmatch(r'(\d+)\s*([smhdw])',value)
    if not m:raise ValueError('Use a duration like 30d, 12h, 2w, or never.')
    seconds=int(m.group(1))*{'s':1,'m':60,'h':3600,'d':86400,'w':604800}[m.group(2)]
    if not 60<=seconds<=10*365*86400:raise ValueError('Duration must be between one minute and ten years.')
    return seconds


def strike_embed(row,total,maximum):
    embed=discord.Embed(title=f"⚠️ Staff strike · #{row['id']}",color=0xe67e22)
    embed.add_field(name='Staff member',value=f"<@{row['user_id']}>",inline=True)
    embed.add_field(name='Issued by',value=f"<@{row['issuer_id']}>",inline=True)
    embed.add_field(name='Strikes issued',value=str(row['amount']),inline=True)
    embed.add_field(name='Current strikes',value=f'{total}/{maximum}',inline=True)
    embed.add_field(name='Expiry',value=f"<t:{row['expires_at']}:F>" if row['expires_at'] else 'Never',inline=True)
    embed.add_field(name='Reason',value=row['reason'],inline=False)
    embed.set_footer(text=f"Strike #{row['id']} · active totals exclude removed and expired records")
    return embed


def log_embed(row):
    labels={'issued':'Strike issued','removed':'Strike removed','expired':'Strike expired','maximum':'Maximum strike limit reached'}
    embed=discord.Embed(title=f"⚠️ {labels[row['kind']]}",color=0xe74c3c if row['kind']=='maximum' else 0xe67e22)
    embed.add_field(name='Staff member',value=f"<@{row['user_id']}>",inline=True)
    embed.add_field(name='Amount',value=str(row['amount']),inline=True)
    embed.add_field(name='Current strikes',value=f"{row['total']}/{row['maximum']}",inline=True)
    embed.add_field(name='Manager',value=f"<@{row['actor_id']}>" if row['actor_id'] else 'Automatic expiry',inline=True)
    embed.add_field(name='Expiry',value=f"<t:{row['expires_at']}:F>" if row['expires_at'] else 'Never',inline=True)
    embed.add_field(name='Reason',value=row['reason'],inline=False)
    if row['removal_reason']:
        embed.add_field(name='Removal reason',value=row['removal_reason'],inline=False)
    embed.set_footer(text=f"Strike #{row['strike_id']} · record #{row['id']}")
    return embed


def _total(c,guild_id,user_id):
    return c.execute("SELECT COALESCE(SUM(remaining),0) FROM staff_strikes WHERE guild_id=? AND user_id=? AND state='active'",(str(guild_id),str(user_id))).fetchone()[0]


def _record(c,kind,row,actor,total,settings,stamp,removal_reason=None,amount=None):
    c.execute("""INSERT INTO staff_strike_events(guild_id,strike_id,kind,user_id,actor_id,amount,reason,occurred_at,total,maximum,expires_at,log_channel_id,removal_reason)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",(row['guild_id'],row['id'],kind,row['user_id'],str(actor) if actor else None,row['amount'] if amount is None else amount,row['reason'],stamp,total,settings['maximum'],row['expires_at'],settings['log_channel_id'],removal_reason))


def _expire(c,settings,stamp):
    if not settings['auto_expiry']:return 0
    rows=c.execute("SELECT * FROM staff_strikes WHERE guild_id=? AND state='active' AND expires_at IS NOT NULL AND expires_at<=? ORDER BY expires_at,id",(settings['guild_id'],stamp)).fetchall()
    for row in rows:
        c.execute("UPDATE staff_strikes SET state='expired',remaining=0 WHERE id=? AND state='active'",(row['id'],))
        _record(c,'expired',row,None,_total(c,row['guild_id'],row['user_id']),settings,stamp,amount=row['remaining'])
    return len(rows)


def remove_in_transaction(c,guild_id,user_id,case_id,actor_id,reason,amount=None):
    """Canonical strike removal; caller owns an active SQLite transaction."""
    settings=c.execute('SELECT * FROM strike_settings WHERE guild_id=?',(str(guild_id),)).fetchone()
    if not settings:raise ValueError('Strike settings are not configured.')
    stamp=now_epoch();_expire(c,settings,stamp)
    row=c.execute("SELECT * FROM staff_strikes WHERE id=? AND guild_id=? AND user_id=? AND state='active'",(int(case_id),str(guild_id),str(user_id))).fetchone()
    if row is None:return None
    remove_amount=row['remaining'] if amount is None else amount
    if isinstance(remove_amount,bool) or not isinstance(remove_amount,int) or not 1<=remove_amount<=row['remaining']:
        raise ValueError(f"Choose an amount between 1 and {row['remaining']} for this strike record.")
    c.execute("UPDATE staff_strikes SET remaining=remaining-?,state=CASE WHEN remaining-?=0 THEN 'removed' ELSE 'active' END,removed_by=?,removed_at=?,remove_reason=? WHERE id=? AND state='active'",(remove_amount,remove_amount,str(actor_id),stamp,reason,int(case_id)))
    c.execute('INSERT INTO staff_strike_removals(guild_id,strike_id,actor_id,amount,reason,removed_at) VALUES(?,?,?,?,?,?)',(str(guild_id),int(case_id),str(actor_id),remove_amount,reason,stamp))
    total=_total(c,guild_id,user_id);_record(c,'removed',row,actor_id,total,settings,stamp,reason,remove_amount)
    return dict(row),total,dict(settings)


class Strikes(commands.Cog):
    def __init__(self,bot):self.bot=bot;self.db=bot.db;self.task=None;self.log_locks={}
    async def cog_load(self):
        # A previous process may have sent a log before stopping; never blindly resend it.
        await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='uncertain' WHERE delivery_state='sending'")
        self.task=asyncio.create_task(self.worker())
    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    settings=await self.db.fetchall('SELECT * FROM strike_settings')
                    for cfg in settings:
                        await self.expire_guild(cfg['guild_id'])
                        await self.flush(cfg['guild_id'])
            except asyncio.CancelledError:raise
            except Exception:log.exception('Strike expiry/log worker failed')
            await asyncio.sleep(30)
    async def settings(self,guild_id):
        # Explicit value also applies to upgraded SQLite tables whose old DEFAULT remains 5.
        await self.db.execute('INSERT OR IGNORE INTO strike_settings(guild_id,maximum) VALUES(?,3)',(str(guild_id),))
        return await self.db.fetchone('SELECT * FROM strike_settings WHERE guild_id=?',(str(guild_id),))
    async def authorised(self,member,*,remove=False,config=False):
        cfg=await load_config(self.db,str(member.guild.id));settings=await self.settings(member.guild.id)
        if manager(member,cfg):return True
        if config:return False
        roles=json.loads(settings['manager_roles'])
        if remove:roles+=json.loads(settings['remove_roles'])
        return member_has_any_role(member,roles)
    async def expire_guild(self,guild_id):
        await self.settings(guild_id)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE');s=c.execute('SELECT * FROM strike_settings WHERE guild_id=?',(str(guild_id),)).fetchone()
                n=_expire(c,s,now_epoch());c.commit();return n
            except Exception:c.rollback();raise
    async def issue(self,guild_id,user_id,actor_id,amount,reason,duration):
        if isinstance(amount,bool) or not isinstance(amount,int) or not 1<=amount<=100 or not isinstance(reason,str) or not 1<=len(reason.strip())<=900:
            raise ValueError('Invalid strike amount or reason.')
        if duration is not None and (isinstance(duration,bool) or not isinstance(duration,int) or not 60<=duration<=10*365*86400):
            raise ValueError('Invalid strike duration.')
        reason=reason.strip()
        await self.settings(guild_id)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE');settings=c.execute('SELECT * FROM strike_settings WHERE guild_id=?',(str(guild_id),)).fetchone();stamp=now_epoch()
                _expire(c,settings,stamp);before=_total(c,guild_id,user_id)
                expires=stamp+duration if duration is not None else None
                cur=c.execute("INSERT INTO staff_strikes(guild_id,user_id,issuer_id,amount,remaining,reason,issued_at,expires_at,state) VALUES(?,?,?,?,?,?,?,?,'active')",(str(guild_id),str(user_id),str(actor_id),amount,amount,reason,stamp,expires))
                row=c.execute('SELECT * FROM staff_strikes WHERE id=?',(cur.lastrowid,)).fetchone();total=before+amount
                _record(c,'issued',row,actor_id,total,settings,stamp)
                if before<settings['maximum']<=total:_record(c,'maximum',row,actor_id,total,settings,stamp)
                c.commit();return dict(row),total,dict(settings)
            except Exception:c.rollback();raise
    async def remove(self,guild_id,user_id,case_id,actor_id,reason,amount=None):
        await self.settings(guild_id)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                result=remove_in_transaction(c,guild_id,user_id,case_id,actor_id,reason,amount)
                c.commit();return result
            except Exception:c.rollback();raise
    async def flush(self,guild_id):
        async with self.log_locks.setdefault(str(guild_id),asyncio.Lock()):
            guild=self.bot.get_guild(int(guild_id))
            if not guild:return
            rows=await self.db.fetchall("SELECT * FROM staff_strike_events WHERE guild_id=? AND delivery_state IN ('pending','uncertain') AND next_attempt<=? ORDER BY id LIMIT 25",(str(guild_id),now_epoch()))
            for row in rows:
                if not row['log_channel_id']:
                    await self.db.execute_changed("UPDATE staff_strike_events SET next_attempt=? WHERE id=? AND delivery_state IN ('pending','uncertain')",(now_epoch()+300,row['id']))
                    continue
                try:
                    channel=guild.get_channel(int(row['log_channel_id'])) or await guild.fetch_channel(int(row['log_channel_id']))
                    if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id:raise RuntimeError('Invalid strike log channel')
                except (discord.HTTPException,RuntimeError):
                    await self.db.execute_changed("UPDATE staff_strike_events SET next_attempt=? WHERE id=? AND delivery_state IN ('pending','uncertain')",(now_epoch()+300,row['id']));continue
                if row['delivery_state']=='uncertain':
                    # A prior response may have been lost. Recover only a unique bot-owned marker.
                    try:
                        if not can_read_history(guild,channel):raise RuntimeError('Cannot verify strike log history')
                        marker=f"Strike #{row['strike_id']} · record #{row['id']}"
                        matches=[]
                        async for msg in channel.history(limit=None):
                            if msg.author.id==self.bot.user.id and any(getattr(e.footer,'text',None)==marker for e in msg.embeds):matches.append(msg)
                        if len(matches)==1:
                            await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='sent',message_id=? WHERE id=? AND delivery_state='uncertain'",(str(matches[0].id),row['id']))
                        else:
                            await self.db.execute_changed("UPDATE staff_strike_events SET next_attempt=? WHERE id=? AND delivery_state='uncertain'",(now_epoch()+300,row['id']))
                    except (discord.HTTPException,RuntimeError):
                        await self.db.execute_changed("UPDATE staff_strike_events SET next_attempt=? WHERE id=? AND delivery_state='uncertain'",(now_epoch()+300,row['id']))
                    continue
                changed=await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='sending' WHERE id=? AND delivery_state='pending'",(row['id'],))
                if not changed:continue
                content=None;allowed=discord.AllowedMentions.none()
                if row['kind']=='maximum':
                    cfg=await load_config(self.db,str(guild.id));settings=await self.settings(guild.id)
                    rid=settings['maximum_alert_role_id']
                    role=guild.get_role(int(rid)) if rid and str(rid).isdigit() and str(rid) in cfg['roles']['manager_role_ids'] else None
                    if role and role.id==guild.default_role.id:role=None
                    content='Management attention required' + (f': {role.mention}' if role else '.')
                    allowed=discord.AllowedMentions(everyone=False,users=False,roles=[role] if role else False,replied_user=False)
                try:
                    msg=await channel.send(content=content,embed=log_embed(row),allowed_mentions=allowed)
                    await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='sent',message_id=? WHERE id=? AND delivery_state='sending'",(str(msg.id),row['id']))
                except (discord.Forbidden,discord.NotFound):
                    await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='pending',next_attempt=? WHERE id=? AND delivery_state='sending'",(now_epoch()+300,row['id']))
                    log.warning('Strike log channel unavailable; saved record will retry')
                except Exception:
                    # A send may have succeeded before its response was lost. Never blindly duplicate it.
                    await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='uncertain' WHERE id=? AND delivery_state='sending'",(row['id'],))
                    log.exception('Strike log record %s delivery uncertain; retained for manual review',row['id'])
    async def resolve_log(self,guild,record_id,confirm_missing):
        async with self.log_locks.setdefault(str(guild.id),asyncio.Lock()):
            row=await self.db.fetchone("SELECT * FROM staff_strike_events WHERE guild_id=? AND id=? AND delivery_state='uncertain'",(str(guild.id),int(record_id)))
            if not row:return 'No uncertain log record with that ID was found.'
            if not confirm_missing:return 'Check the log channel and set confirm_log_missing:true only if the record is absent.'
            try:
                channel=guild.get_channel(int(row['log_channel_id'])) or await guild.fetch_channel(int(row['log_channel_id']))
                if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or not can_read_history(guild,channel):raise RuntimeError('Cannot verify log channel history')
                marker=f"Strike #{row['strike_id']} · record #{row['id']}"
                matches=[]
                async for msg in channel.history(limit=None):
                    if msg.author.id==self.bot.user.id and any(getattr(e.footer,'text',None)==marker for e in msg.embeds):matches.append(msg)
                if len(matches)>1:return 'Multiple matching log messages exist. Inspect them manually; nothing was resent.'
                if len(matches)==1:
                    await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='sent',message_id=? WHERE id=? AND delivery_state='uncertain'",(str(matches[0].id),record_id))
                    return 'The existing log record was recovered; nothing was resent.'
                await self.db.execute_changed("UPDATE staff_strike_events SET delivery_state='pending',next_attempt=0 WHERE id=? AND delivery_state='uncertain'",(record_id,))
                return 'The absent log was queued for delivery. Check the strike log channel shortly.'
            except (discord.HTTPException,RuntimeError,TypeError,ValueError):
                return 'Could not safely check the log channel. Nothing was resent.'

    async def public_configured_log(self,guild,settings):
        if not settings['log_channel_id']:return None
        try:
            channel=guild.get_channel(int(settings['log_channel_id'])) or await guild.fetch_channel(int(settings['log_channel_id']))
            if isinstance(channel,discord.TextChannel) and channel.guild.id==guild.id and guild.me is not None:
                perms=channel.permissions_for(guild.me)
                if perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history:return channel
        except (ValueError,discord.HTTPException):pass
        return None


class StrikeGroup(app_commands.Group):
    def __init__(self,bot):super().__init__(name='strikes',description='Manage staff strikes');self.bot=bot
    async def permitted(self,interaction,*,remove=False,config=False):
        return bool(interaction.guild and isinstance(interaction.user,discord.Member) and await self.bot.get_cog('Strikes').authorised(interaction.user,remove=remove,config=config))
    @app_commands.command(name='alert-role',description='Choose one manager role for maximum-strike alerts')
    @app_commands.describe(role='One configured Manager role to mention',clear='Remove the role alert')
    async def alert_role(self,interaction:discord.Interaction,role:discord.Role=None,clear:bool=False):
        if not await self.permitted(interaction,config=True):return await interaction.response.send_message('Only Manager+ can configure strike alerts.',ephemeral=True)
        if (role is None)==(not clear):return await interaction.response.send_message('Choose one Manager role or set clear to true.',ephemeral=True)
        guild=interaction.guild;gid=str(guild.id);cfg=await load_config(self.bot.db,gid)
        if role and (role.guild.id!=guild.id or role.is_default() or str(role.id) not in cfg['roles']['manager_role_ids']):
            return await interaction.response.send_message('Choose one configured Manager role in this server, not @everyone.',ephemeral=True)
        cog=self.bot.get_cog('Strikes');await cog.settings(gid)
        async with self.bot.db._lock:
            c=self.bot.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                old=c.execute('SELECT maximum_alert_role_id FROM strike_settings WHERE guild_id=?',(gid,)).fetchone()['maximum_alert_role_id']
                new=str(role.id) if role else None
                c.execute('UPDATE strike_settings SET maximum_alert_role_id=? WHERE guild_id=?',(new,gid))
                c.execute('INSERT INTO strike_alert_role_audit(guild_id,actor_id,old_role_id,new_role_id,changed_at) VALUES(?,?,?,?,?)',(gid,str(interaction.user.id),old,new,now_epoch()))
                c.commit()
            except Exception:c.rollback();raise
        await interaction.response.send_message('Maximum-strike alert role saved. Only this role will be mentioned in the strike log.' if role else 'Maximum-strike role mention disabled.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='config',description='Configure staff strikes (Manager+)')
    @app_commands.choices(role_action=[app_commands.Choice(name='Add strike manager',value='add_manager'),app_commands.Choice(name='Remove strike manager',value='remove_manager'),app_commands.Choice(name='Add strike remover',value='add_remove'),app_commands.Choice(name='Remove strike remover',value='remove_remove')])
    @app_commands.describe(default_expiry='Duration such as 30d or never',role='Role to add or remove',role_action='How to change that role',resolve_log_id='Uncertain log record ID to review',confirm_log_missing='True only after inspecting the log channel for that record')
    async def config(self,interaction:discord.Interaction,maximum:app_commands.Range[int,1,100]=None,default_expiry:str=None,dm_enabled:bool=None,announcement_channel:discord.TextChannel=None,log_channel:discord.TextChannel=None,auto_expiry:bool=None,role:discord.Role=None,role_action:app_commands.Choice[str]=None,clear_announcement:bool=False,resolve_log_id:int=None,confirm_log_missing:bool=False):
        if not await self.permitted(interaction,config=True):return await interaction.response.send_message('Only existing Manager+ or Discord administrators can configure strikes.',ephemeral=True)
        if resolve_log_id is not None:
            if any(x is not None for x in (maximum,default_expiry,dm_enabled,announcement_channel,log_channel,auto_expiry,role,role_action)) or clear_announcement:
                return await interaction.response.send_message('Resolve a log separately from other configuration changes.',ephemeral=True)
            await interaction.response.defer(ephemeral=True,thinking=True)
            cog=self.bot.get_cog('Strikes');result=await cog.resolve_log(interaction.guild,resolve_log_id,confirm_log_missing)
            await interaction.followup.send(result,ephemeral=True)
            if 'queued for delivery' in result:await cog.flush(interaction.guild.id)
            return
        if confirm_log_missing:return await interaction.response.send_message('Provide the uncertain log record ID.',ephemeral=True)
        if (role is None)!=(role_action is None):return await interaction.response.send_message('Choose both a role and a role action.',ephemeral=True)
        if role and (role.guild.id!=interaction.guild.id or role.is_default()):return await interaction.response.send_message('Choose a server role other than @everyone.',ephemeral=True)
        if role_action and role_action.value not in ('add_manager','remove_manager','add_remove','remove_remove'):return await interaction.response.send_message('Invalid role action.',ephemeral=True)
        if announcement_channel and clear_announcement:return await interaction.response.send_message('Choose a channel or clear it, not both.',ephemeral=True)
        for channel in (announcement_channel,log_channel):
            if channel and channel.guild.id!=interaction.guild.id:return await interaction.response.send_message('Choose a channel in this server.',ephemeral=True)
        try: parsed=duration_seconds(default_expiry) if default_expiry is not None else 'unchanged'
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        cog=self.bot.get_cog('Strikes');await cog.settings(interaction.guild.id)
        config_error=None
        async with cog.db._lock:
            c=cog.db._conn
            try:
                c.execute('BEGIN IMMEDIATE');old=c.execute('SELECT * FROM strike_settings WHERE guild_id=?',(str(interaction.guild.id),)).fetchone()
                managers=json.loads(old['manager_roles']);removers=json.loads(old['remove_roles'])
                if role:
                    arr=managers if role_action.value.endswith('manager') else removers
                    if role_action.value.startswith('add_') and str(role.id) not in arr and len(arr)>=20:
                        raise ValueError('Each strike role list is limited to 20 roles.')
                    if role_action.value.startswith('add_') and str(role.id) not in arr:arr.append(str(role.id))
                    if role_action.value.startswith('remove_') and str(role.id) in arr:arr.remove(str(role.id))
                c.execute('UPDATE strike_settings SET maximum=?,default_duration=?,dm_enabled=?,announce_channel_id=?,log_channel_id=?,auto_expiry=?,manager_roles=?,remove_roles=? WHERE guild_id=?',(maximum if maximum is not None else old['maximum'],old['default_duration'] if parsed=='unchanged' else parsed,int(dm_enabled) if dm_enabled is not None else old['dm_enabled'],None if clear_announcement else str(announcement_channel.id) if announcement_channel else old['announce_channel_id'],str(log_channel.id) if log_channel else old['log_channel_id'],int(auto_expiry) if auto_expiry is not None else old['auto_expiry'],json.dumps(managers),json.dumps(removers),str(interaction.guild.id)))
                current=c.execute('SELECT * FROM strike_settings WHERE guild_id=?',(str(interaction.guild.id),)).fetchone()
                if log_channel and current['log_channel_id'] != old['log_channel_id']:
                    # Only never-confirmed, safe-to-retry records move to the new destination.
                    c.execute("UPDATE staff_strike_events SET log_channel_id=?,next_attempt=0 WHERE guild_id=? AND delivery_state='pending'",(current['log_channel_id'],str(interaction.guild.id)))
                _expire(c,current,now_epoch())
                if current['maximum'] < old['maximum']:
                    users=c.execute("SELECT user_id,SUM(remaining) total,MAX(id) latest FROM staff_strikes WHERE guild_id=? AND state='active' GROUP BY user_id",(str(interaction.guild.id),)).fetchall()
                    for user in users:
                        if current['maximum'] <= user['total'] < old['maximum']:
                            case=c.execute('SELECT * FROM staff_strikes WHERE id=?',(user['latest'],)).fetchone()
                            _record(c,'maximum',case,interaction.user.id,user['total'],current,now_epoch())
                c.commit()
            except ValueError as exc:
                c.rollback();config_error=str(exc)
            except Exception:c.rollback();raise
        if config_error:return await interaction.response.send_message(config_error,ephemeral=True)
        s=await cog.settings(interaction.guild.id)
        expiry='Never' if s['default_duration'] is None else f"{s['default_duration']//86400}d" if s['default_duration']%86400==0 else f"{s['default_duration']} seconds"
        announce_text = '<#' + s['announce_channel_id'] + '>' if s['announce_channel_id'] else 'not set'
        logs_text = '<#' + s['log_channel_id'] + '>' if s['log_channel_id'] else 'not set'
        managers_text = ', '.join('<@&'+r+'>' for r in json.loads(s['manager_roles'])) or 'none'
        removers_text = ', '.join('<@&'+r+'>' for r in json.loads(s['remove_roles'])) or 'none'
        undelivered=(await cog.db.fetchone("SELECT COUNT(*) n FROM staff_strike_events WHERE guild_id=? AND delivery_state!='sent'",(str(interaction.guild.id),)))['n']
        unresolved=await cog.db.fetchall("SELECT id,delivery_state FROM staff_strike_events WHERE guild_id=? AND delivery_state!='sent' ORDER BY id LIMIT 8",(str(interaction.guild.id),))
        pending_text=', '.join(f"#{r['id']} ({r['delivery_state']})" for r in unresolved) or 'none'
        text = (f"Max: **{s['maximum']}** · Default expiry: **{expiry}** · DMs: **{'on' if s['dm_enabled'] else 'off'}** · Automatic expiry: **{'on' if s['auto_expiry'] else 'off'}**\n"
                f"Announcement: {announce_text} · Logs: {logs_text}\nStrike managers: {managers_text}\nStrike removers: {removers_text}\nUnconfirmed log records: {undelivered} · {pending_text}")
        await interaction.response.send_message(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='remove',description='Remove an active strike record')
    async def remove(self,interaction:discord.Interaction,user:discord.Member,case_id:int,reason:str='Removed by manager',amount:app_commands.Range[int,1,100]=None):
        if not await self.permitted(interaction,remove=True):return await interaction.response.send_message('You are not authorised to remove strikes.',ephemeral=True)
        if not can_target(interaction.user,user):return await interaction.response.send_message('You cannot act on yourself, the server owner, a bot, or a member at or above your highest role.',ephemeral=True)
        reason=reason.strip()
        if not 1<=len(reason)<=900:return await interaction.response.send_message('Enter a removal reason up to 900 characters.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        cog=self.bot.get_cog('Strikes')
        try:result=await cog.remove(interaction.guild.id,user.id,case_id,interaction.user.id,reason,amount)
        except ValueError as exc:return await interaction.followup.send(str(exc),ephemeral=True)
        if not result:return await interaction.followup.send('No active strike with that ID was found for this member.',ephemeral=True)
        case,total,s=result;removed_amount=case['remaining'] if amount is None else amount
        await cog.flush(interaction.guild.id)
        pending=(await cog.db.fetchone("SELECT COUNT(*) n FROM staff_strike_events WHERE strike_id=? AND delivery_state!='sent'",(case_id,)))['n']
        warning=' A log delivery is unconfirmed; check /strikes config and the console.' if pending else ''
        await interaction.followup.send(f'Removed {removed_amount} point(s) from strike #{case_id}. Current total: {total}/{s["maximum"]}. The original history is retained.'+warning,ephemeral=True)
    @app_commands.command(name='mine',description='Privately view your own strike balance and recent history')
    async def mine(self,interaction:discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        cog=self.bot.get_cog('Strikes')
        await cog.expire_guild(interaction.guild.id)
        settings=await cog.settings(interaction.guild.id)
        total=(await self.bot.db.fetchone("SELECT COALESCE(SUM(remaining),0) AS n FROM staff_strikes WHERE guild_id=? AND user_id=? AND state='active'",(str(interaction.guild.id),str(interaction.user.id))))['n']
        rows=await self.bot.db.fetchall('SELECT id,amount,remaining,reason,issued_at,expires_at,state,remove_reason FROM staff_strikes WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 6',(str(interaction.guild.id),str(interaction.user.id)))
        embed=discord.Embed(title='Your strike record',description=f"Active balance: **{total}/{settings['maximum']}**",color=0xe67e22)
        for row in rows[:5]:
            issued=f"<t:{int(row['issued_at'])}:F>" if row['issued_at'] else 'unknown'
            expires=f"<t:{int(row['expires_at'])}:F>" if row['expires_at'] else 'Never'
            reason=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['reason'] or '').split())))[:650] or 'Not recorded'
            value=f"State: {str(row['state']).title()} · Issued {int(row['amount'])} · Active {int(row['remaining'])}\nIssued {issued} · Expires {expires}\nReason: {reason}"
            if row['remove_reason']:
                removal=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['remove_reason']).split())))[:max(0,1024-len(value)-16)]
                if removal:value+=f"\nRemoval note: {removal}"
            embed.add_field(name=f"Strike #{row['id']}",value=value,inline=False)
        if not rows:embed.add_field(name='History',value='No strike records were found for your account.',inline=False)
        if len(rows)>5:embed.set_footer(text='Showing your 5 most recent records; ask a manager if you need older history.')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='info',description='View a staff member’s strike history')
    async def info(self,interaction:discord.Interaction,user:discord.User,page:app_commands.Range[int,1]=1):
        if not await self.permitted(interaction,remove=True):return await interaction.response.send_message('Only authorised strike managers or removers can view strike history.',ephemeral=True)
        cog=self.bot.get_cog('Strikes');await cog.expire_guild(interaction.guild.id)
        s=await cog.settings(interaction.guild.id)
        total=(await self.bot.db.fetchone("SELECT COALESCE(SUM(remaining),0) n FROM staff_strikes WHERE guild_id=? AND user_id=? AND state='active'",(str(interaction.guild.id),str(user.id))))['n']
        rows=await self.bot.db.fetchall('SELECT * FROM staff_strikes WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 2 OFFSET ?',(str(interaction.guild.id),str(user.id),(page-1)*2))
        embed=discord.Embed(title=f'⚠️ Strike history · {user.display_name}',description=f'Current strikes: **{total}/{s["maximum"]}** · Page {page}',color=0xe67e22)
        for r in rows:
            value=f"Issued: {r['amount']} · Active: {r['remaining']} · {r['state'].title()} · Issued: <t:{r['issued_at']}:F>\nExpires: " + (f"<t:{r['expires_at']}:F>" if r['expires_at'] else 'Never') + f" · Manager: <@{r['issuer_id']}>"
            if r['removed_by']:value+=f"\nLast removal by <@{r['removed_by']}>"
            embed.add_field(name=f"Strike #{r['id']}",value=value,inline=False)
            embed.add_field(name='Reason',value=r['reason'],inline=False)
            if r['remove_reason']:embed.add_field(name='Removal reason',value=r['remove_reason'],inline=False)
        if not rows:embed.add_field(name='History',value='No records on this page.',inline=False)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class StrikeCommands(commands.Cog):
    def __init__(self,bot):self.bot=bot
    @app_commands.command(name='strike',description='Issue staff strikes')
    @app_commands.describe(endsin='Expiry like 30d or 2w; omit for the configured default, or use never')
    async def strike(self,interaction:discord.Interaction,user:discord.Member,amount:app_commands.Range[int,1,100],reason:str,endsin:str=None):
        cog=self.bot.get_cog('Strikes')
        if not interaction.guild or not isinstance(interaction.user,discord.Member) or not await cog.authorised(interaction.user):return await interaction.response.send_message('Only authorised strike managers can issue strikes.',ephemeral=True)
        if not can_target(interaction.user,user):return await interaction.response.send_message('You cannot strike yourself, the server owner, a bot, or a member at or above your highest role.',ephemeral=True)
        cfg=await load_config(cog.db,str(interaction.guild.id))
        if not target_is_staff(user,cfg):return await interaction.response.send_message('This member does not have a configured staff role.',ephemeral=True)
        reason=reason.strip()
        if not 1<=len(reason)<=900:return await interaction.response.send_message('A reason of up to 900 characters is required.',ephemeral=True)
        settings=await cog.settings(interaction.guild.id)
        if not await cog.public_configured_log(interaction.guild,settings):return await interaction.response.send_message('Configure a strike log channel with View Channel, Send Messages, Embed Links and Read Message History before issuing strikes.',ephemeral=True)
        try:duration=duration_seconds(endsin) if endsin is not None else settings['default_duration']
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        await interaction.response.defer(thinking=True)
        row,total,settings=await cog.issue(interaction.guild.id,user.id,interaction.user.id,amount,reason,duration)
        embed=strike_embed(row,total,settings['maximum']);dm='DMs disabled.'
        if settings['dm_enabled']:
            from cogs.private_strikes import strike_appeal_dm_view
            try:await user.send(embed=embed,view=strike_appeal_dm_view(interaction.guild.id,row['id'],user.id),allowed_mentions=discord.AllowedMentions.none());dm='DM sent.'
            except Exception:
                log.warning('Strike DM could not be delivered')
                dm='DM delivery could not be confirmed.'
        try:
            await interaction.followup.send(content=dm,embed=embed,allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception('Strike was committed but its command-channel announcement was not confirmed')
            await cog.flush(interaction.guild.id)
            try:await interaction.followup.send(f'Strike #{row["id"]} was recorded, but its channel announcement could not be confirmed. Do not issue it again; check the logs.',ephemeral=True)
            except discord.HTTPException:pass
            return
        if settings['announce_channel_id'] and str(interaction.channel.id)!=settings['announce_channel_id']:
            try:
                ch=interaction.guild.get_channel(int(settings['announce_channel_id'])) or await interaction.guild.fetch_channel(int(settings['announce_channel_id']))
                if not isinstance(ch,discord.TextChannel) or ch.guild.id!=interaction.guild.id:raise RuntimeError('Invalid strike announcement channel')
                await ch.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
            except (discord.HTTPException,RuntimeError):log.warning('Could not send strike announcement; strike remains recorded')
        await cog.flush(interaction.guild.id)
        outstanding=(await cog.db.fetchone("SELECT COUNT(*) n FROM staff_strike_events WHERE strike_id=? AND delivery_state!='sent'",(row['id'],)))['n']
        if outstanding:
            await interaction.followup.send('The strike was recorded, but a log or escalation notice has not been confirmed. Check /strikes config and the console; do not issue it again.',ephemeral=True)

    @app_commands.command(name='strikelist',description='View active staff strikes')
    async def strikelist(self,interaction:discord.Interaction,page:app_commands.Range[int,1]=1):
        cog=self.bot.get_cog('Strikes')
        if not interaction.guild or not isinstance(interaction.user,discord.Member) or not await cog.authorised(interaction.user,remove=True):return await interaction.response.send_message('Only authorised strike managers or removers can view active strikes.',ephemeral=True)
        await cog.expire_guild(interaction.guild.id);s=await cog.settings(interaction.guild.id)
        rows=await cog.db.fetchall("SELECT s.*, (SELECT COALESCE(SUM(x.remaining),0) FROM staff_strikes x WHERE x.guild_id=s.guild_id AND x.user_id=s.user_id AND x.state='active') AS active_total FROM staff_strikes s WHERE s.guild_id=? AND s.state='active' ORDER BY s.id DESC LIMIT 4 OFFSET ?",(str(interaction.guild.id),(page-1)*4))
        embed=discord.Embed(title=f'⚠️ Active staff strikes · page {page}',description=f"Maximum strikes: {s['maximum']}",color=0xe67e22)
        for r in rows:
            expiry=f"<t:{r['expires_at']}:F>" if r['expires_at'] else 'Never'
            embed.add_field(name=f"Strike #{r['id']} · {r['remaining']} active (issued {r['amount']})",value=f"<@{r['user_id']}> · Total: {r['active_total']}/{s['maximum']} · Expires: {expiry}\nManager: <@{r['issuer_id']}>",inline=False)
            embed.add_field(name='Reason',value=r['reason'],inline=False)
        if not rows:embed.add_field(name='Active strikes',value='None on this page.',inline=False)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
