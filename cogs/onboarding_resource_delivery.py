"""Restart-safe delivery of long onboarding resource sections."""
import discord
from core.onboarding_resources import parts_for,superseded,digest


async def deliver_parts(service,guild,member,channel,config,verify):
    gid,uid=str(guild.id),str(member.id);db=service.db
    try:desired=parts_for(config,gid,uid)
    except ValueError as exc:
        await service.update(gid,uid,resources_state='uncertain',last_error=str(exc));return False
    existing=await db.fetchall('SELECT * FROM staff_onboarding_resource_parts WHERE guild_id=? AND user_id=?',(gid,uid))
    rows={(r['section'],r['part']):r for r in existing}
    for section,part in sorted(set(desired)|set(rows)):
        row=rows.get((section,part));content=desired.get((section,part),superseded(gid,uid,section,part));expected=digest(content)
        if row and (row['state'] in ('uncertain','sending','editing') or row['channel_id']!=str(channel.id)):
            await service.update(gid,uid,resources_state='uncertain',last_error=f'Unconfirmed resource part {section} {part+1}; manager review required');return False
        if row and row['state']=='sent' and row['content_hash']==expected:continue
        if not await verify():
            await service.update(gid,uid,notebook_state='uncertain',last_error='Notebook privacy could not be verified; resource delivery paused');return False
        if row and row['message_id']:
            try:message=await channel.fetch_message(int(row['message_id']))
            except discord.HTTPException:
                await service.update(gid,uid,last_error=f'Cannot fetch {section} resource part {part+1}; no duplicate posted');return False
            if str(message.author.id)!=str(service.bot.user.id):
                await db.execute("UPDATE staff_onboarding_resource_parts SET state='uncertain' WHERE guild_id=? AND user_id=? AND section=? AND part=?",(gid,uid,section,part))
                await service.update(gid,uid,resources_state='uncertain',last_error='Stored resource part is not bot-owned');return False
            await db.execute("UPDATE staff_onboarding_resource_parts SET state='editing',content_hash=? WHERE guild_id=? AND user_id=? AND section=? AND part=?",(expected,gid,uid,section,part))
            try:await message.edit(content=content,allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                await db.execute("UPDATE staff_onboarding_resource_parts SET state='uncertain' WHERE guild_id=? AND user_id=? AND section=? AND part=?",(gid,uid,section,part))
                await service.update(gid,uid,resources_state='uncertain',last_error=f'Resource part {section} {part+1} update unconfirmed; inspect before resolving');return False
        else:
            await db.execute("""INSERT INTO staff_onboarding_resource_parts(guild_id,user_id,section,part,channel_id,state,content_hash)
                VALUES(?,?,?,?,?,'sending',?) ON CONFLICT(guild_id,user_id,section,part) DO UPDATE SET state='sending',content_hash=excluded.content_hash""",(gid,uid,section,part,str(channel.id),expected))
            try:message=await channel.send(content=content,allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                await db.execute("UPDATE staff_onboarding_resource_parts SET state='uncertain' WHERE guild_id=? AND user_id=? AND section=? AND part=?",(gid,uid,section,part))
                await service.update(gid,uid,resources_state='uncertain',last_error=f'Resource part {section} {part+1} delivery unconfirmed; inspect before resolving');return False
        await db.execute("UPDATE staff_onboarding_resource_parts SET state='sent',message_id=?,content_hash=? WHERE guild_id=? AND user_id=? AND section=? AND part=?",(str(message.id),expected,gid,uid,section,part))
    return True
