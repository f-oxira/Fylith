"""Owner-controlled /admin audit destination."""
import logging
import discord
from discord import app_commands
from core.checks import is_server_owner_or_operator
from core.database import now_iso

log=logging.getLogger('admin-audit')

async def record_admin(bot, guild, actor, target, action, kind, amount, result):
    try:
        await bot.db.execute('INSERT INTO admin_command_attempts(guild_id,actor_id,target_id,action,kind,amount,result,created_at) VALUES(?,?,?,?,?,?,?,?)',(str(guild.id),str(actor.id),str(target.id),action,kind,amount,result,now_iso()))
        row=await bot.db.fetchone('SELECT channel_id FROM admin_log_config WHERE guild_id=?',(str(guild.id),))
        if not row:
            log.warning('Admin audit channel not configured for server %s',guild.id); return False
        channel=guild.get_channel(int(row['channel_id']))
        if channel is None: log.warning('Admin audit channel missing for server %s',guild.id); return False
        # Fail closed if the channel has been made visible to other non-admin members.
        allowed_ids={guild.owner_id, guild.me.id}
        if channel.permissions_for(guild.default_role).view_channel:
            log.error('Admin audit channel is public; refusing delivery'); return False
        if not guild.chunked:
            await guild.chunk(cache=True)
        if not guild.chunked:
            log.error('Member list incomplete; refusing admin audit delivery'); return False
        for role in guild.roles:
            if not role.permissions.administrator and channel.permissions_for(role).view_channel:
                log.error('A role can view the admin audit; refusing delivery'); return False
        for member in guild.members:
            if member.id not in allowed_ids and not member.guild_permissions.administrator and channel.permissions_for(member).view_channel:
                log.error('Admin audit channel is visible to other members; refusing delivery'); return False
        embed=discord.Embed(title='Admin command',description=f'**Action:** /admin {action} {kind}\n**Manager:** <@{actor.id}>\n**Member:** <@{target.id}>\n**Amount:** {amount}\n**Result:** {result}',color=0x5865f2, timestamp=discord.utils.utcnow())
        await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none()); return True
    except Exception:
        log.exception('Failed to write or send admin audit event');return False

class AdminLogGroup(app_commands.Group):
    def __init__(self,bot): super().__init__(name='adminlog',description='Configure the private admin-action audit',default_permissions=discord.Permissions.none());self.bot=bot
    @app_commands.command(name='setup',description='Create or repair the admin-action log channel')
    async def setup(self, interaction:discord.Interaction):
        guild=interaction.guild
        if not is_server_owner_or_operator(guild,interaction.user): return await interaction.response.send_message('Only the server owner or a designated bot operator can configure this.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        if not guild.me: return await interaction.followup.send('Bot member not available; try again.',ephemeral=True)
        overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,embed_links=True,read_message_history=True)}
        row=await self.bot.db.fetchone('SELECT channel_id FROM admin_log_config WHERE guild_id=?',(str(guild.id),))
        channel=guild.get_channel(int(row['channel_id'])) if row else None
        try:
            if not isinstance(channel,discord.TextChannel):
                channel=await guild.create_text_channel('admin-action-logs',overwrites=overwrites,reason='Owner-configured admin audit')
            else:
                await channel.edit(overwrites=overwrites,reason='Repair admin audit privacy')
            await self.bot.db.execute('INSERT INTO admin_log_config(guild_id,channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id',(str(guild.id),str(channel.id)))
        except discord.HTTPException:
            log.exception('Failed to set up admin audit')
            return await interaction.followup.send('Could not configure the channel. Check Manage Channels and try again.',ephemeral=True)
        await interaction.followup.send(f'Admin action log configured: {channel.mention}. Discord administrators can always view it. Review channel access after role or permission changes.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
