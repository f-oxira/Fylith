"""Interactive per-action moderation settings, backed by the v28.27 tables."""
import discord
from discord import ui
from core.database import now_epoch
from core.interaction_errors import SafeView
from cogs.moderation import ACTIONS, ModerationConfig, log_channel_problem


async def permitted(bot, interaction):
    return await ModerationConfig(bot).permitted(interaction)


async def page(bot, guild, action):
    rows=await bot.db.fetchall('SELECT role_id FROM moderation_permissions WHERE guild_id=? AND action=? ORDER BY role_id',(str(guild.id),action))
    settings=await bot.db.fetchone('SELECT log_channel_id FROM moderation_settings WHERE guild_id=?',(str(guild.id),))
    rolelist=', '.join(f'<@&{r["role_id"]}>' for r in rows) or 'None — only the server owner may run this action.'
    embed=discord.Embed(title='Moderation Configuration',description='Choose a command, then add or remove one or more roles. Changes are saved immediately.',color=0x5865f2)
    embed.add_field(name=action.title()+' roles',value=rolelist[:1024],inline=False)
    cid=settings['log_channel_id'] if settings else None
    embed.add_field(name='Moderation log channel',value=f'<#{cid}>' if cid else 'Not configured — moderation is blocked.',inline=False)
    embed.set_footer(text='Proof threads inherit the log channel’s visibility.')
    return embed


class ActionSelect(ui.Select):
    def __init__(self,bot,action):
        self.bot=bot
        super().__init__(placeholder='Choose a moderation command',options=[discord.SelectOption(label=a.title(),value=a,default=a==action) for a in ACTIONS],row=0)
    async def callback(self,interaction):
        action=self.values[0]
        await interaction.response.edit_message(embed=await page(self.bot,interaction.guild,action),view=ModerationView(self.bot,action),allowed_mentions=discord.AllowedMentions.none())


class RoleChanges(ui.RoleSelect):
    def __init__(self,bot,action,adding):
        self.bot,self.action,self.adding=bot,action,adding
        super().__init__(placeholder='Add roles' if adding else 'Remove roles',min_values=1,max_values=25,row=1 if adding else 2)
    async def callback(self,interaction):
        roles=list(self.values);guild=interaction.guild
        if any(role.guild.id!=guild.id or role.is_default() for role in roles):
            return await interaction.response.send_message('Choose server roles other than @everyone.',ephemeral=True)
        gid=str(guild.id)
        async with self.bot.db._lock:
            c=self.bot.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                for role in roles:
                    if self.adding:c.execute('INSERT OR IGNORE INTO moderation_permissions(guild_id,action,role_id) VALUES(?,?,?)',(gid,self.action,str(role.id)))
                    else:c.execute('DELETE FROM moderation_permissions WHERE guild_id=? AND action=? AND role_id=?',(gid,self.action,str(role.id)))
                    c.execute('INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)',(gid,str(interaction.user.id),'role_add' if self.adding else 'role_remove',self.action+':'+str(role.id),now_epoch()))
                c.commit()
            except Exception:c.rollback();raise
        await interaction.response.edit_message(embed=await page(self.bot,guild,self.action),view=ModerationView(self.bot,self.action),allowed_mentions=discord.AllowedMentions.none())


class LogChannel(ui.ChannelSelect):
    def __init__(self,bot,action):
        self.bot,self.action=bot,action
        super().__init__(placeholder='Choose moderation log channel',channel_types=[discord.ChannelType.text],min_values=1,max_values=1,row=3)
    async def callback(self,interaction):
        channel=self.values[0];guild=interaction.guild
        # Resolved selector entries can be partial. Verify a full channel object.
        channel=guild.get_channel(channel.id)
        issue=log_channel_problem(guild,channel)
        if issue:return await interaction.response.send_message(issue,ephemeral=True)
        gid=str(guild.id)
        async with self.bot.db._lock:
            c=self.bot.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT INTO moderation_settings(guild_id,log_channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET log_channel_id=excluded.log_channel_id',(gid,str(channel.id)))
                c.execute('INSERT INTO moderation_config_audit(guild_id,actor_id,action,target,created_at) VALUES(?,?,?,?,?)',(gid,str(interaction.user.id),'log_channel',str(channel.id),now_epoch()))
                c.commit()
            except Exception:c.rollback();raise
        await interaction.response.edit_message(embed=await page(self.bot,guild,self.action),view=ModerationView(self.bot,self.action),allowed_mentions=discord.AllowedMentions.none())


class BackButton(ui.Button):
    def __init__(self,bot):super().__init__(label='Back to Config',style=discord.ButtonStyle.secondary,row=4);self.bot=bot
    async def callback(self,interaction):
        cog=self.bot.get_cog('ConfigDashboard')
        if not cog:return await interaction.response.send_message('Configuration is unavailable.',ephemeral=True)
        await cog.open_dashboard(interaction)


class ModerationView(SafeView):
    def __init__(self,bot,action='mute'):
        super().__init__(timeout=900);self.bot=bot
        self.add_item(ActionSelect(bot,action));self.add_item(RoleChanges(bot,action,True));self.add_item(RoleChanges(bot,action,False));self.add_item(LogChannel(bot,action));self.add_item(BackButton(bot))
    async def interaction_check(self,interaction):
        if not await super().interaction_check(interaction):return False
        if not await permitted(self.bot,interaction):
            await interaction.response.send_message('Only Manager+ or Discord administrators can configure moderation.',ephemeral=True);return False
        return True


async def open_moderation(bot,interaction):
    if not await permitted(bot,interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can configure moderation.',ephemeral=True)
    await interaction.response.send_message(embed=await page(bot,interaction.guild,'mute'),view=ModerationView(bot),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
