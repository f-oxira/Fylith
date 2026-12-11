"""Registration and safe movement of ticket channels."""
from __future__ import annotations
import asyncio
import discord
from core.ticket_permissions import category_ticket_overwrites
from core.category_refresh import snapshot,dump
from core.database import now_epoch
from discord import app_commands
from core.checks import is_owner_or_admin, manager_plus_roles
from core.config_store import load_config, save_config
from cogs.tickets import can_manage_specific_ticket, sensitive_manager, TICKET_TYPE_STAFF_REPORT, STATUS_OPEN


async def can_manage_config(bot, interaction):
    if not interaction.guild or not isinstance(interaction.user,discord.Member):return False
    return sensitive_manager(interaction.user,await load_config(bot.db,str(interaction.guild.id)))


def report_destination_safe(guild, category, cfg):
    if str(category.id) == str(cfg['channels'].get('general_ticket_category_id')):
        return False
    if category.permissions_for(guild.default_role).view_channel:
        return False
    managers = {str(r.id) for r in manager_plus_roles(guild, cfg)}
    ids = cfg['roles']['staff_team_role_ids'] + cfg['roles']['high_staff_role_ids'] + cfg['roles']['ticket_manager_role_ids']
    for rid in set(ids) - managers:
        role = guild.get_role(int(rid))
        if role and category.permissions_for(role).view_channel:
            return False
    return True


class CategoryGroup(app_commands.Group):
    @app_commands.command(name='add', description='Register an existing ticket destination category')
    async def add(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        if not await can_manage_config(self.bot, interaction):
            return await interaction.response.send_message('Only Manager+ and administrators can configure ticket categories.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        ids = cfg['channels']['ticket_move_category_ids']
        if str(category.id) not in ids:
            ids.append(str(category.id)); await save_config(self.bot.db, str(interaction.guild.id), cfg)
        await interaction.response.send_message(f'Registered **{category.name}** for `/tickets move`.', ephemeral=True)

    @app_commands.command(name='remove', description='Unregister a ticket destination category')
    async def remove(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        if not await can_manage_config(self.bot, interaction):
            return await interaction.response.send_message('Only Manager+ and administrators can configure ticket categories.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        ids = cfg['channels']['ticket_move_category_ids']
        if str(category.id) in ids:
            ids.remove(str(category.id)); await save_config(self.bot.db, str(interaction.guild.id), cfg)
        await interaction.response.send_message(f'Unregistered **{category.name}**; the category was not deleted.', ephemeral=True)

    @app_commands.command(name='create', description='Create and register a private ticket category')
    async def create(self, interaction: discord.Interaction, name: str):
        guild = interaction.guild
        if not await can_manage_config(self.bot, interaction):
            return await interaction.response.send_message('Only Manager+ and administrators can create ticket categories.', ephemeral=True)
        name = name.strip()
        if not name or len(name) > 100:
            return await interaction.response.send_message('Provide a category name of 1–100 characters.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: discord.PermissionOverwrite(view_channel=True, manage_channels=True)}
        ids = cfg['roles']['staff_team_role_ids'] + cfg['roles']['high_staff_role_ids'] + cfg['roles']['manager_role_ids'] + cfg['roles']['ticket_manager_role_ids']
        for rid in ids:
            role = guild.get_role(int(rid))
            if role: overwrites[role] = discord.PermissionOverwrite(view_channel=True)
        if len(overwrites) > 100:
            return await interaction.response.send_message('Too many permission overwrites. Simplify staff roles first.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            category = await guild.create_category(name, overwrites=overwrites, reason=f'Ticket category created by {interaction.user}')
        except discord.HTTPException:
            return await interaction.followup.send('Could not create the category. Check Manage Channels and role permissions.', ephemeral=True)
        cfg['channels']['ticket_move_category_ids'].append(str(category.id))
        await save_config(self.bot.db, str(guild.id), cfg)
        await interaction.followup.send(f'Created and registered **{category.name}**. Review its permissions before use.', ephemeral=True)


class TicketCategoriesGroup(app_commands.Group):
    category = CategoryGroup(name='category', description='Configure ticket move categories')
    def __init__(self, bot):
        super().__init__(name='tickets', description='Move tickets and manage destination categories')
        self.bot = bot
        self.get_command('category').bot = bot

    async def perform_move(self, interaction, category, registered):
        cog = self.bot.get_cog('Tickets')
        ticket, guild, channel = await cog._ticket_or_error(interaction)
        if ticket is None: return
        cfg = await load_config(self.bot.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not can_manage_specific_ticket(interaction.user, cfg, ticket):
            return await interaction.response.send_message('You do not have permission to move this ticket.', ephemeral=True)
        if ticket['status'] != STATUS_OPEN:
            return await interaction.response.send_message('Only open tickets can be moved.', ephemeral=True)
        # Test and production channels must remain in their separate categories.
        try:
            is_test = bool(ticket['is_test'])
        except (KeyError, IndexError):
            is_test = False
        test_cfg = await self.bot.db.fetchone('SELECT category_id FROM test_ticket_settings WHERE guild_id=?',(str(guild.id),))
        if is_test or (test_cfg and str(category.id) == test_cfg['category_id']):
            return await interaction.response.send_message('Test tickets must stay in their separate test category; live tickets cannot be moved there.', ephemeral=True)
        # Staff Team may use registered destinations, not bypass the destination list.
        if not registered and not await can_manage_config(self.bot, interaction):
            return await interaction.response.send_message('Only Manager+ and administrators can move tickets to unregistered categories.', ephemeral=True)
        if registered and str(category.id) not in cfg['channels']['ticket_move_category_ids']:
            return await interaction.response.send_message('That category is not registered. An administrator can use `/tickets category add`.', ephemeral=True)
        if ticket['ticket_type'] == TICKET_TYPE_STAFF_REPORT and not report_destination_safe(guild, category, cfg):
            return await interaction.response.send_message('That category is not private to Manager+. Choose a private category and review its permissions.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with cog._close_locks.setdefault(channel.id,asyncio.Lock()):
            current=await cog._get_ticket_from_channel(guild,channel.id)
            if not current or current['status']!=STATUS_OPEN:return await interaction.followup.send('Ticket changed or closed; no move was performed.',ephemeral=True)
            tracked=await self.bot.db.fetchone('SELECT * FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',(ticket['id'],str(guild.id)))
            if tracked and tracked['state']!='ready':return await interaction.followup.send('This ticket has an unresolved permission refresh; ask a manager to review it before moving.',ephemeral=True)
            try:
                # Explicitly keep ticket overwrites, not the destination category's permissions.
                await channel.edit(category=category, sync_permissions=False, reason=f'Ticket moved by {interaction.user}')
            except discord.HTTPException:
                return await interaction.followup.send('Could not move the ticket. Check Manage Channels and category permissions.', ephemeral=True)
            await self.bot.db.execute('UPDATE tickets SET category_id=? WHERE id=?', (str(category.id),ticket['id']))
            if tracked:
                try:
                    baseline=dump(snapshot(category_ticket_overwrites(guild,category)))
                    await self.bot.db.execute("UPDATE ticket_category_refresh SET category_id=?,baseline=?,updated_at=?,last_error=NULL WHERE ticket_id=? AND state='ready'",(str(category.id),baseline,now_epoch(),ticket['id']))
                except ValueError:
                    await self.bot.db.execute("UPDATE ticket_category_refresh SET state='paused',last_error='Destination category is not safely verifiable',updated_at=? WHERE ticket_id=?",(now_epoch(),ticket['id']))
        await interaction.followup.send(f'Ticket moved to **{category.name}**; its channel permission overwrites were preserved.', ephemeral=True)

    @app_commands.command(name='move', description='Move this ticket to a registered category')
    async def move(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        await self.perform_move(interaction, category, True)

    @app_commands.command(name='moveany', description='Move this ticket to any permitted category')
    async def moveany(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        await self.perform_move(interaction, category, False)
