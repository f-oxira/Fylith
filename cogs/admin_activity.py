"""Manager-only, per-server manual staff activity corrections."""
import discord
from discord import app_commands
from core.config_store import load_config
from cogs.staff import tier
from cogs.admin_log import record_admin

class AdjustmentGroup(app_commands.Group):
    def __init__(self, *, name, direction):
        super().__init__(name=name, description='Add or remove staff activity counts')
        self.direction = direction
        self.bot = None

    async def apply(self, interaction, member, amount, kind):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message('This command is for server members.', ephemeral=True)
        action = 'add' if self.direction > 0 else 'remove'
        cfg = await load_config(self.bot.db, str(guild.id))
        if tier(interaction.user, cfg) not in ('admin', 'manager'):
            await record_admin(self.bot,guild,interaction.user,member,action,kind,amount,'Denied: insufficient permission')
            return await interaction.response.send_message('Only Manager+ and administrators can adjust counts.', ephemeral=True)
        if member.bot:
            await record_admin(self.bot,guild,interaction.user,member,action,kind,amount,'Denied: bot target')
            return await interaction.response.send_message('Bot accounts cannot be adjusted.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        delta = self.direction * amount
        try:
            await self.bot.db.adjust_staff_activity(guild.id, member.id, interaction.user.id, kind, delta, self.bot.user.id)
        except ValueError as exc:
            await record_admin(self.bot,guild,interaction.user,member,action,kind,amount,'Rejected: '+str(exc))
            return await interaction.followup.send(str(exc), ephemeral=True)
        logged = await record_admin(self.bot,guild,interaction.user,member,action,kind,amount,'Completed')
        await self.bot.storage.sync_database()
        await interaction.followup.send(f'Adjusted {member.mention} {kind} by {delta:+d} in this server. Weekly and all-time totals were updated.' + ('' if logged else ' Warning: private admin log delivery failed or is not configured.'), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='tickets', description='Adjust ticket counts for a member')
    async def tickets(self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 1000000]):
        await self.apply(interaction, member, amount, 'tickets')

    @app_commands.command(name='gw', description='Adjust giveaway counts for a member')
    async def gw(self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 1000000]):
        await self.apply(interaction, member, amount, 'giveaways')

class AdminGroup(app_commands.Group):
    add = AdjustmentGroup(name='add', direction=1)
    remove = AdjustmentGroup(name='remove', direction=-1)
    def __init__(self, bot):
        super().__init__(name='admin', description='Manager+ activity corrections', default_permissions=discord.Permissions.none())
        self.get_command('add').bot = bot
        self.get_command('remove').bot = bot
