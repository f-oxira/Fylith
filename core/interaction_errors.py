"""Make failed interactions visible without exposing tracebacks in Discord."""
import logging
import discord

log = logging.getLogger('bot.interactions')

async def report_interaction_error(interaction, error):
    log.error('Interaction %s failed', getattr(interaction, 'id', '?'), exc_info=(type(error), error, error.__traceback__))
    underlying = getattr(error, 'original', error)
    if isinstance(underlying, (discord.app_commands.CommandSignatureMismatch, discord.app_commands.CommandNotFound)):
        text = 'Discord is using an outdated command. Restart the latest bot and wait for global commands to refresh; if it continues, share the console error with an administrator.'
    elif isinstance(underlying, discord.Forbidden):
        text = 'Discord denied this action. Check my View Channel, Send Messages, Read History and Manage Channels permissions.'
    elif isinstance(underlying, discord.NotFound):
        text = 'A required Discord channel, message or user was not found. Check the configured channels and try again.'
    else:
        text = f'The action failed (reference {getattr(interaction, "id", "unknown")}). Check the bot console for the traceback.'
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        log.exception('Could not send interaction error response')

class SafeView(discord.ui.View):
    async def interaction_check(self, interaction):
        from core.runtime_control import allow_interaction
        return await allow_interaction(interaction)
    async def on_error(self, interaction, error, item):
        await report_interaction_error(interaction, error)

class SafeModal(discord.ui.Modal):
    async def interaction_check(self, interaction):
        from core.runtime_control import allow_interaction
        return await allow_interaction(interaction)
    async def on_error(self, interaction, error):
        await report_interaction_error(interaction, error)
