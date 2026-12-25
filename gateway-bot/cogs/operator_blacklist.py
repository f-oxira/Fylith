"""Operator management of the existing per-server ticket/giveaway blacklists."""
import re
import discord
from core.checks import is_operator
from core.config_store import load_config
from core.database import now_iso
from core.blacklists import notify_user
from cogs.operator_view import OperatorDismiss

async def reply(message, text):
    from cogs.operator_view import su_reply
    await su_reply(message,text)

async def run(bot,message,args):
    if not is_operator(message.author): return await reply(message,'Not authorised.')
    guild=message.guild
    if args and args[0].isdigit():
        guild=bot.get_guild(int(args[0]));args=args[1:]
        if guild is None: return await reply(message,'The bot is not connected to that server.')
    if guild is None: return await reply(message,'In DMs, provide the server ID before tickets or gw.')
    if len(args)<2 or args[0] not in ('tickets','gw') or args[1] not in ('add','remove','check','list'):
        return await reply(message,'Usage: `.su blacklist tickets|gw add|remove|check user|role ID [reason]` or `.su blacklist tickets|gw list`.')
    scope,action=args[:2];system='ticket' if scope=='tickets' else 'giveaway';gid=str(guild.id)
    table='ticket_blacklist' if system=='ticket' else 'giveaway_blacklist'
    if action=='list' and len(args)==2:
        users=await bot.db.fetchall(f'SELECT user_id FROM {table} WHERE guild_id=? ORDER BY id DESC LIMIT 40',(gid,))
        roles=await bot.db.fetchall('SELECT role_id FROM role_blacklist WHERE guild_id=? AND system=? ORDER BY added_at DESC LIMIT 40',(gid,system))
        from cogs.operator_dashboard import audit
        await audit(bot,message.author.id,'blacklist '+system+' list','completed',gid)
        return await reply(message,'Users: '+(', '.join(f"<@{r['user_id']}>" for r in users) or 'None')+'\nRoles: '+(', '.join(r['role_id'] for r in roles) or 'None')+'\nShowing up to 40 of each.')
    if len(args)<4 or args[2] not in ('user','role'):
        return await reply(message,'Specify user or role and an ID or mention.')
    kind=args[2]; match=re.fullmatch(r'(?:<@!?(\d+)>|<@&(\d+)>|(\d+))',args[3])
    if not match or (kind=='user' and match.group(2)) or (kind=='role' and match.group(1)):
        return await reply(message,'Provide a valid matching user or role ID or mention.')
    target=next(x for x in match.groups() if x);reason=' '.join(args[4:]).strip()
    if len(reason)>1000: return await reply(message,'Reason must be at most 1000 characters.')
    if action in ('check','remove') and reason: return await reply(message,'Unexpected extra arguments.')
    cfg=await load_config(bot.db,gid)
    if action=='add' and cfg['blacklists'].get('reason_mandatory',True) and not reason: return await reply(message,'A reason is required by server configuration.')
    if kind=='role':
        role=guild.get_role(int(target))
        if action=='add' and (role is None or role.is_default()): return await reply(message,'Choose an existing non-default server role.')
        row=await bot.db.fetchone('SELECT 1 FROM role_blacklist WHERE guild_id=? AND system=? AND role_id=?',(gid,system,target))
    else:
        row=await bot.db.fetchone(f'SELECT 1 FROM {table} WHERE guild_id=? AND user_id=?',(gid,target))
    if action=='check':
        from cogs.operator_dashboard import audit
        await audit(bot,message.author.id,'blacklist '+system+' check','completed',f'{gid}:{target}')
        return await reply(message,f"{kind.title()} {f'<@{target}>' if kind=='user' else target}: "+('blacklisted' if row else 'not directly blacklisted')+'. Role-based matches are checked separately.')
    if action=='remove' and not row: return await reply(message,'This entry is not on that blacklist.')
    # Keep change and durable operator audit in one transaction.
    async with bot.db._lock:
        try:
            db=bot.db._conn;db.execute('BEGIN IMMEDIATE')
            if kind=='user' and action=='add': db.execute(f"INSERT INTO {table}(guild_id,user_id,reason,staff_id,added_at) VALUES(?,?,?,?,?) ON CONFLICT(guild_id,user_id) DO UPDATE SET reason=excluded.reason,staff_id=excluded.staff_id,added_at=excluded.added_at",(gid,target,reason,str(message.author.id),now_iso()))
            elif kind=='user': db.execute(f'DELETE FROM {table} WHERE guild_id=? AND user_id=?',(gid,target))
            elif action=='add': db.execute('INSERT INTO role_blacklist(guild_id,system,role_id,reason,staff_id,added_at) VALUES(?,?,?,?,?,?) ON CONFLICT(guild_id,system,role_id) DO UPDATE SET reason=excluded.reason,staff_id=excluded.staff_id,added_at=excluded.added_at',(gid,system,target,reason,str(message.author.id),now_iso()))
            else: db.execute('DELETE FROM role_blacklist WHERE guild_id=? AND system=? AND role_id=?',(gid,system,target))
            db.execute('INSERT INTO su_audit(operator_id,action,target,result,created_at) VALUES(?,?,?,?,?)',(str(message.author.id),f'blacklist {system} {action} {kind}',f'{gid}:{target}','completed',now_iso()))
            db.commit()
        except Exception:
            db.rollback();raise
    dm=''
    if kind=='user' and action=='add':
        member=guild.get_member(int(target))
        if member is None:
            try: member=await bot.fetch_user(int(target))
            except discord.HTTPException: member=None
        delivered=await notify_user(member,guild,system,reason) if member else False
        dm=' DM delivered.' if delivered else ' DM not delivered.'
    if cfg['blacklists'].get('log_actions',True):
        await bot.log_event(guild,'blacklist_added' if action=='add' else 'blacklist_removed',
            f'Operator {message.author.id} {action} {kind} {target} on {system} blacklist.' + (f' Reason: {reason[:1000]}' if reason else ''),
            channel_id=cfg['blacklists'].get('log_channel_id'))
    await bot.storage.sync_database()
    await reply(message,f"{kind.title()} {f'<@{target}>' if kind=='user' else target} {'added to' if action=='add' else 'removed from'} the {system} blacklist."+dm)
