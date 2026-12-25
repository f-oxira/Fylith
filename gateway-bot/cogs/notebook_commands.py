"""Manager configuration for staff notebook guide links."""
from __future__ import annotations

import discord
from discord import app_commands

from core.database import now_epoch
from cogs.private_strikes import is_manager


class NotebookGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='notebook', description='Configure staff notebook settings')
        self.bot = bot

    @app_commands.command(name='guidechannel', description='Set the guide channel linked from staff notebooks')
    @app_commands.describe(channel='Staff guide channel linked in new and refreshed notebook welcomes')
    async def guidechannel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message('This command is for server managers.', ephemeral=True)
        if channel.guild.id != guild.id:
            return await interaction.response.send_message('Choose a text channel from this server.', ephemeral=True)
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure the notebook guide channel.', ephemeral=True)

        gid = str(guild.id)
        channel_id = str(channel.id)
        await self.bot.db.execute(
            """INSERT INTO staff_onboarding_settings(guild_id,guide_channel_id)
               VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET guide_channel_id=excluded.guide_channel_id""",
            (gid, channel_id),
        )
        # Refresh existing welcome embeds through the ordinary privacy-checked,
        # idempotent notebook delivery path; uncertain sends remain untouched.
        await self.bot.db.execute_changed(
            """UPDATE staff_onboarding_members
               SET resources_state='dirty',updated_at=?
               WHERE guild_id=? AND notebook_id IS NOT NULL AND resources_message_id IS NOT NULL
                 AND resources_state IN ('sent','parts') AND status IN ('accepted','completed')""",
            (now_epoch(), gid),
        )
        await self.bot.db.execute(
            """INSERT INTO staff_onboarding_events(guild_id,actor_id,kind,created_at,detail)
               VALUES(?,?,'guide_channel_configured',?,?)""",
            (gid, str(interaction.user.id), now_epoch(), channel_id),
        )
        await interaction.response.send_message(
            f'Notebook welcomes will link to {channel.mention}. Existing notebook welcome embeds will refresh after privacy checks.',
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
