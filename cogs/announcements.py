"""Manager-controlled plain and embedded server announcements."""
import logging
import discord
from discord import app_commands
from core.config_store import load_config
from core.onboarding_resources import utf16_length
from cogs.tickets import sensitive_manager as manager

log = logging.getLogger('announcements')


class AnnounceGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='announce', description='Post a server announcement')
        self.bot = bot

    async def post(self, interaction, channel, *, text=None, embed=None, mentions=False):
        guild, actor = interaction.guild, interaction.user
        if guild is None or not isinstance(actor, discord.Member):
            return await interaction.response.send_message('Server members only.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if not manager(actor, cfg):
            return await interaction.response.send_message('Only Manager+ and administrators can send announcements.', ephemeral=True)
        channel = channel or interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            return await interaction.response.send_message('Choose a text channel in this server.', ephemeral=True)
        if guild.me is None:
            return await interaction.response.send_message('The bot member is unavailable.', ephemeral=True)
        user_perms, bot_perms = channel.permissions_for(actor), channel.permissions_for(guild.me)
        if not (user_perms.view_channel and user_perms.send_messages and bot_perms.view_channel and bot_perms.send_messages and (embed is None or bot_perms.embed_links)):
            return await interaction.response.send_message('You and the bot must be able to view and send in the target channel; the bot also needs Embed Links for embeds.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        allowed = discord.AllowedMentions.none()
        if mentions:
            from cogs.announcement_config import policy
            p=await policy(self.bot.db,guild.id)
            if not p['enabled']:
                return await interaction.followup.send('Announcement mentions are disabled. Enable them in the announcement configuration first.',ephemeral=True)
            if p['broadcast']!='none' and not (getattr(user_perms,'mention_everyone',False) and getattr(bot_perms,'mention_everyone',False)):
                return await interaction.followup.send('Both you and the bot need Mention Everyone in the destination for this broadcast.',ephemeral=True)
            roles=[]
            for rid in p['roles']:
                role=guild.get_role(int(rid))
                if not role or role.is_default():return await interaction.followup.send('An allowed role is missing or invalid; update the announcement settings.',ephemeral=True)
                if not role.mentionable and not (getattr(user_perms,'mention_everyone',False) and getattr(bot_perms,'mention_everyone',False)):
                    return await interaction.followup.send('Both you and the bot need Mention Everyone to notify a non-mentionable role.',ephemeral=True)
                roles.append(role)
            if p['broadcast']!='none' and text and ('@here' if p['broadcast']=='everyone' else '@everyone') in text:
                return await interaction.followup.send('The message contains a different broadcast mention than the configured one. Remove it before retrying.',ephemeral=True)
            users=[discord.Object(id=int(uid)) for uid in p['users']]
            tokens=([f"@{p['broadcast']}"] if p['broadcast']!='none' else [])+[r.mention for r in roles]+[f'<@{u.id}>' for u in users]
            content=' '.join(tokens)
            if text:content=(content+'\n' if content else '')+text
            if utf16_length(content)>2000:return await interaction.followup.send('The announcement and configured mentions exceed Discord’s 2,000-character content limit; shorten the text or recipient list.',ephemeral=True)
            text=content or None
            allowed=discord.AllowedMentions(everyone=p['broadcast']!='none',roles=roles,users=users,replied_user=False)
        try:
            await channel.send(content=text, embed=embed, allowed_mentions=allowed)
        except discord.HTTPException:
            log.exception('Announcement could not be confirmed in channel %s', channel.id)
            return await interaction.followup.send('Could not confirm the announcement. Check the channel before retrying to avoid a duplicate.', ephemeral=True)
        await interaction.followup.send(f'Announcement posted in {channel.mention}. ' + ('Configured mentions were requested.' if mentions else 'Mentions were disabled.'), ephemeral=True)

    @app_commands.command(name='config', description='Configure optional announcement mentions')
    async def config(self,interaction:discord.Interaction):
        from cogs.announcement_config import open_config
        await open_config(self.bot,interaction)

    @app_commands.command(name='plain', description='Post a plain-text announcement')
    @app_commands.describe(message='Announcement text', channel='Destination; defaults to this channel')
    async def plain(self, interaction: discord.Interaction, message: str, channel: discord.TextChannel = None, mentions: bool = False):
        message = message.strip()
        if not 1 <= utf16_length(message) <= 2000:
            return await interaction.response.send_message('Enter 1–2000 characters.', ephemeral=True)
        await self.post(interaction, channel, text=message, mentions=mentions)

    @app_commands.command(name='embed', description='Post an embedded announcement')
    @app_commands.describe(title='Embed title', message='Announcement text', channel='Destination; defaults to this channel')
    async def embed(self, interaction: discord.Interaction, title: str, message: str, channel: discord.TextChannel = None, mentions: bool = False):
        title, message = title.strip(), message.strip()
        if not 1 <= utf16_length(title) <= 256 or not 1 <= utf16_length(message) <= 4000:
            return await interaction.response.send_message('Use a title up to 256 characters and message up to 4000 characters.', ephemeral=True)
        await self.post(interaction, channel, embed=discord.Embed(title=title, description=message, color=0x5865f2), mentions=mentions)
