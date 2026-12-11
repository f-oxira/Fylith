"""Operator-only alternate entry point for staff count adjustments."""
import logging
import re
import discord
from cogs.admin_log import record_admin
from cogs.operator_view import su_reply
from cogs.operator_audit import begin, finish

log = logging.getLogger('bot.operator_admin')

async def adjust(bot, message, args):
    from core.checks import is_operator
    if not is_operator(message.author):
        return await su_reply(message, 'You are not authorised to use this command.')
    # One durable record per invocation, including invalid requests. No raw
    # command content or reasons are retained in the operator audit.
    audit_id = await begin(bot, message.author.id, 'admin')
    async def reject(text):
        await finish(bot,audit_id,'rejected')
        return await su_reply(message,text)
    try:
        allow_negative = bool(args and args[-1] == '-000')
        if allow_negative: args = args[:-1]
        if len(args) not in (5,6) or args[1] not in ('add','remove') or args[2] not in ('tickets','gw') or (allow_negative and args[1] != 'remove'):
            return await reject('Usage: `.su admin add|remove tickets|gw [SERVER_ID] @MEMBER|MEMBER_ID AMOUNT [-000]`')
        action,metric=args[1:3]
        if len(args)==5:
            if message.guild is None: return await reject('In DMs, provide a server ID.')
            gid=str(message.guild.id);target,raw_amount=args[3:]
        else: gid,target,raw_amount=args[3:]
        match=re.fullmatch(r'<@!?(\d+)>|(\d+)',target)
        if not gid.isdigit() or not raw_amount.isdigit() or not match:
            return await reject('Provide a numeric server ID, a member mention or ID, and a positive amount.')
        uid=match.group(1) or match.group(2);amount=int(raw_amount)
        if not 1 <= amount <= 1000000: return await reject('Amount must be between 1 and 1000000.')
        await bot.db.execute('UPDATE su_audit SET action=?,target=? WHERE id=?',(f'admin {action} {metric}' + (' -000' if allow_negative else ''),f'{gid}:{uid}',audit_id))
        guild=bot.get_guild(int(gid))
        if guild is None: return await reject('The bot is not connected to that server, or the server ID is invalid.')
        member=guild.get_member(int(uid))
        if member is None:
            try: member=await guild.fetch_member(int(uid))
            except discord.NotFound: return await reject('That member was not found in the server.')
            except discord.HTTPException:
                log.exception('Member lookup failed')
                return await reject('Could not check the member. Check bot permissions and connectivity.')
        if member.bot:
            await record_admin(bot,guild,message.author,member,action,metric,amount,'Denied: bot target')
            return await reject('Bot accounts cannot be adjusted.')
        kind='tickets' if metric=='tickets' else 'giveaways';delta=amount if action=='add' else -amount
        try:
            await bot.db.adjust_staff_activity(guild.id,member.id,message.author.id,kind,delta,bot.user.id,allow_negative=allow_negative,operator_audit_id=audit_id)
        except ValueError as exc:
            await finish(bot,audit_id,'rejected')
            await record_admin(bot,guild,message.author,member,action,metric,amount,'Rejected: '+str(exc))
            return await su_reply(message,str(exc))
        # The database commits the primary operation and SU audit together.
    except Exception:
        try: await finish(bot,audit_id,'failed')
        except Exception: log.exception('Could not finish SU audit record')
        raise
    sent=await record_admin(bot,guild,message.author,member,action,metric,amount,'Completed (negative override)' if allow_negative else 'Completed')
    await bot.storage.sync_database()
    await su_reply(message,f'Adjusted {kind} by {delta:+d} for member {member.id} in server {guild.id}.' + ('' if sent else ' Warning: server admin-log delivery failed or is not configured.'))
