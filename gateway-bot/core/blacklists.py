"""Shared blacklist role handling. Ticket and giveaway lists remain independent."""
from core.database import now_iso
from core.config_store import load_config
import discord
import logging

log = logging.getLogger("blacklists")

async def notify_user(user, guild, system, reason):
    """Notify only directly blacklisted users; failure never reverses the entry."""
    scope = "opening tickets" if system == "ticket" else "entering giveaways"
    description = f"You have been blacklisted from {scope} in **{discord.utils.escape_markdown(guild.name)}**."
    if reason:
        description += f"\nReason: {reason[:1000]}"
    embed = discord.Embed(title="Blacklist notice", description=description, color=0xe74c3c)
    try:
        await user.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException as exc:
        log.warning("Blacklist DM failed for %s: %s", user.id, exc)
        return False


async def blocked_by_role(db, guild_id, system, member):
    rows = await db.fetchall('SELECT role_id FROM role_blacklist WHERE guild_id=? AND system=?', (str(guild_id), system))
    if not rows:
        return False
    if member is None:
        return True  # fail closed if roles cannot be established
    roles = {str(role.id) for role in member.roles}
    return any(row['role_id'] in roles for row in rows)

async def update_role(cog, interaction, role, reason, system, adding):
    cfg = await load_config(cog.db, str(interaction.guild.id))
    allowed = cog._can_manage_ticket_blacklist(interaction.user, cfg) if system == 'ticket' else cog._can_manage(interaction.user, cfg, 'blacklist_manager')
    if not allowed:
        return await interaction.response.send_message('You do not have permission to manage this blacklist.', ephemeral=True)
    if adding and cfg['blacklists'].get('reason_mandatory', True) and not reason:
        return await interaction.response.send_message('A reason is required.', ephemeral=True)
    if adding:
        await cog.db.execute('INSERT INTO role_blacklist (guild_id,system,role_id,reason,staff_id,added_at) VALUES (?,?,?,?,?,?) ON CONFLICT(guild_id,system,role_id) DO UPDATE SET reason=excluded.reason,staff_id=excluded.staff_id,added_at=excluded.added_at', (str(interaction.guild.id),system,str(role.id),reason,str(interaction.user.id),now_iso()))
    else:
        await cog.db.execute('DELETE FROM role_blacklist WHERE guild_id=? AND system=? AND role_id=?', (str(interaction.guild.id),system,str(role.id)))
    await cog.bot.log_event(interaction.guild, 'blacklist_added' if adding else 'blacklist_removed', f'{interaction.user} {"added" if adding else "removed"} role {role.name} ({role.id}) {"to" if adding else "from"} the {system} blacklist.')
    await interaction.response.send_message(f'{role.mention} {"added to" if adding else "removed from"} the {system} blacklist.', ephemeral=True)

async def view(cog, interaction, system):
    from core.config_store import load_config
    cfg=await load_config(cog.db,str(interaction.guild.id))
    allowed=cog._can_manage_ticket_blacklist(interaction.user,cfg) if system=='ticket' else cog._can_manage(interaction.user,cfg,'blacklist_manager')
    if not allowed:
        return await interaction.response.send_message('You do not have permission to view this blacklist.',ephemeral=True)
    table = 'ticket_blacklist' if system == 'ticket' else 'giveaway_blacklist'
    users=await cog.db.fetchall(f'SELECT user_id, reason FROM {table} WHERE guild_id=? ORDER BY added_at DESC LIMIT 30',(str(interaction.guild.id),))
    roles=await cog.db.fetchall('SELECT role_id, reason FROM role_blacklist WHERE guild_id=? AND system=? ORDER BY added_at DESC LIMIT 30',(str(interaction.guild.id),system))
    import discord
    embed=discord.Embed(title=f'{system.title()} blacklist',description='Showing up to 30 users and 30 roles. A matching user or role is blocked.',color=0xe74c3c)
    embed.add_field(name='Users',value=('\n'.join(f"<@{r['user_id']}> — {(r['reason'] or 'no reason')[:100]}" for r in users) or 'None')[:1024],inline=False)
    embed.add_field(name='Roles',value=('\n'.join(f"<@&{r['role_id']}> — {(r['reason'] or 'no reason')[:100]}" for r in roles) or 'None')[:1024],inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
