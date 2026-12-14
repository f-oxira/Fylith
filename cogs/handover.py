"""Staff handovers: transfer an open support ticket to another team category."""
from __future__ import annotations

import asyncio
from typing import Literal
import discord
from discord import app_commands
from discord.ext import commands

from core.category_refresh import snapshot, dump
from core.config_store import load_config, save_config
from core.category_refresh import snapshot, dump
from core.handover import handover_embed, handover_permission_plan
from core.interaction_errors import SafeModal
from core.ticket_permissions import category_ticket_overwrites
from cogs.tickets import (
    STATUS_OPEN,
    TICKET_TYPE_GENERAL,
    can_manage_specific_ticket,
    can_manage_ticket,
    is_manager_only_ticket,
    sensitive_manager,
)

_VISIBLE_UNRESOLVED_STATES = ('prepared', 'uncertain', 'moved', 'notice_uncertain')


def _id(value):
    return str(value) if value is not None else None


def _special_category_ids(cfg, test_category_id=None):
    channels = cfg['channels']
    values = {
        channels.get('staff_report_category_id'),
        channels.get('winner_ticket_category_id'),
        channels.get('reopen_ticket_category_id'),
        test_category_id,
    }
    return {str(value) for value in values if value is not None}


class HandoverReasonModal(SafeModal):
    def __init__(self, cog, *, guild_id: int, channel_id: int, actor_id: int, category_id: int):
        super().__init__(title='Hand over this support ticket')
        self.cog = cog
        self.guild_id = int(guild_id)
        self.channel_id = int(channel_id)
        self.actor_id = int(actor_id)
        self.category_id = int(category_id)
        self.reason = discord.ui.TextInput(
            label='Handover reason',
            placeholder='Why is another staff team taking this ticket?',
            max_length=300,
            required=True,
        )
        self.info = discord.ui.TextInput(
            label='Notes for the receiving team',
            placeholder='What has happened, and what should the next team know?',
            style=discord.TextStyle.paragraph,
            max_length=1000,
            required=True,
        )
        self.add_item(self.reason)
        self.add_item(self.info)

    async def on_submit(self, interaction: discord.Interaction):
        if (interaction.guild is None or interaction.guild.id != self.guild_id
                or interaction.channel_id != self.channel_id or interaction.user.id != self.actor_id):
            return await interaction.response.send_message(
                'This handover form is no longer valid in this server, ticket, or account.', ephemeral=True)
        reason = str(self.reason.value or '').strip()
        info = str(self.info.value or '').strip()
        if not reason or not info:
            return await interaction.response.send_message('Both a reason and receiving-team notes are required.', ephemeral=True)
        await self.cog.perform_handover(interaction, self.category_id, reason, info)


class Handover(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def _context(self, guild, channel_id, actor, category_id):
        """Revalidate ticket, actor, destination, privacy, and owner access."""
        if guild is None or not isinstance(actor, discord.Member):
            return None, 'Handovers can only be used by staff inside a server ticket.'
        channel = guild.get_channel(int(channel_id))
        if not isinstance(channel, discord.TextChannel):
            try:
                channel = await guild.fetch_channel(int(channel_id))
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                return None, 'The ticket channel could not be verified; nothing was changed.'
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            return None, 'Handovers can only be used inside a text ticket channel.'
        ticket = await self.bot.db.fetchone(
            'SELECT * FROM tickets WHERE guild_id=? AND channel_id=?', (str(guild.id), str(channel.id)))
        if not ticket:
            return None, 'This channel is not a registered ticket.'
        cfg = await load_config(self.bot.db, str(guild.id))
        if not can_manage_specific_ticket(actor, cfg, ticket):
            return None, 'You do not have permission to hand over this ticket.'
        if ticket['status'] != STATUS_OPEN:
            return None, 'Only open tickets can be handed over.'
        if (ticket['ticket_type'] != TICKET_TYPE_GENERAL or bool(ticket['is_test'])
                or is_manager_only_ticket(ticket)):
            return None, 'Only ordinary live support tickets can be handed over. Staff reports, winner tickets, test tickets, and manager-only recreations are excluded.'
        if _id(ticket['category_id']) != _id(channel.category_id):
            return None, 'The ticket category differs from its saved record. Ask a manager to inspect it before handing it over.'

        category = guild.get_channel(int(category_id))
        if not isinstance(category, discord.CategoryChannel) or category.guild.id != guild.id:
            return None, 'Choose an existing category in this server.'
        configured = {str(value) for value in cfg['channels'].get('handover_category_ids', [])}
        if str(category.id) not in configured:
            return None, 'That is not a configured handover category. Ask a Manager+ to add it with `/handover-config add`.'
        if str(category.id) == _id(channel.category_id):
            return None, 'This ticket is already in that category.'
        test = await self.bot.db.fetchone('SELECT category_id FROM test_ticket_settings WHERE guild_id=?', (str(guild.id),))
        if str(category.id) in _special_category_ids(cfg, test['category_id'] if test else None):
            return None, 'That category is reserved for reports, winner tickets, manager-only recreations, or isolated tests.'
        try:
            category_ticket_overwrites(guild, category)
        except ValueError as exc:
            return None, str(exc)
        except (discord.HTTPException, discord.ClientException):
            return None, 'The destination category permissions could not be verified.'

        bot_member = guild.me
        if bot_member is None or not channel.permissions_for(bot_member).manage_channels:
            return None, 'The bot needs Manage Channels in this ticket to hand it over.'
        destination_permissions = category.permissions_for(bot_member)
        if not (destination_permissions.view_channel and destination_permissions.send_messages
                and destination_permissions.embed_links and destination_permissions.read_message_history
                and destination_permissions.manage_channels):
            return None, 'The bot needs View Channel, Send Messages, Embed Links, Read Message History, and Manage Channels in the destination category.'
        try:
            owner = guild.get_member(int(ticket['creator_id']))
            if owner is None:
                owner = await guild.fetch_member(int(ticket['creator_id']))
        except (discord.NotFound, discord.Forbidden):
            return None, 'The ticket owner is no longer available in this server, so their access cannot be safely restored.'
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            return None, 'The ticket owner could not be verified; no handover was performed.'

        refresh = await self.bot.db.fetchone(
            'SELECT state,channel_id,category_id FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',
            (ticket['id'], str(guild.id)))
        if refresh and (refresh['state'] != 'ready' or refresh['channel_id'] != str(channel.id)
                        or refresh['category_id'] != _id(channel.category_id)):
            return None, 'This ticket has a pending or mismatched permission refresh. Ask a manager to resolve it first.'
        pending = await self.bot.db.fetchone(
            "SELECT id FROM ticket_handover_history WHERE guild_id=? AND ticket_id=? AND state IN ('prepared','uncertain','moved','notice_uncertain') ORDER BY id DESC LIMIT 1",
            (str(guild.id), ticket['id']))
        if pending:
            return None, f'Handover #{pending["id"]} has an uncertain result; a manager must inspect it before another handover.'
        return {
            'ticket': ticket,
            'guild': guild,
            'channel': channel,
            'category': category,
            'owner': owner,
            'bot_member': bot_member,
            'config': cfg,
            'refresh': refresh,
        }, None

    async def begin_handover(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        context, error = await self._context(interaction.guild, interaction.channel_id, interaction.user, category.id)
        if error:
            return await interaction.response.send_message(error, ephemeral=True)
        await interaction.response.send_modal(HandoverReasonModal(
            self, guild_id=interaction.guild.id, channel_id=interaction.channel_id,
            actor_id=interaction.user.id, category_id=category.id))

    async def perform_handover(self, interaction, category_id, reason, info):
        if not await interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        tickets = self.bot.get_cog('Tickets')
        if tickets is None:
            return await interaction.followup.send('Ticket services are unavailable; no handover was performed.', ephemeral=True)
        async with tickets._close_locks.setdefault(int(interaction.channel_id), asyncio.Lock()):
            context, error = await self._context(interaction.guild, interaction.channel_id, interaction.user, category_id)
            if error:
                return await interaction.followup.send(error, ephemeral=True)
            ticket = context['ticket']
            guild = context['guild']
            channel = context['channel']
            category = context['category']
            try:
                overwrites, baseline = handover_permission_plan(
                    guild, category, context['owner'], context['bot_member'])
                planned_snapshot = dump(snapshot(overwrites))
                original_snapshot = dump(snapshot(channel.overwrites))
            except (ValueError, TypeError) as exc:
                return await interaction.followup.send(f'Cannot safely plan this handover: {exc}', ephemeral=True)
            try:
                handover_id = await self.bot.db.create_ticket_handover_event(
                    guild.id, ticket['id'], channel.id, category.id, interaction.user.id, reason, info,
                    before_overwrites=original_snapshot, desired_overwrites=planned_snapshot,
                    target_baseline=baseline)
            except ValueError as exc:
                return await interaction.followup.send(str(exc), ephemeral=True)
            except Exception:
                return await interaction.followup.send('Could not save the handover record; the ticket was not moved.', ephemeral=True)

            error_detail = None
            try:
                # Clone the receiving category's overwrites and add only the
                # owner and bot grants. A ticket cannot remain Discord-synced
                # after its private owner overwrite is restored.
                await channel.edit(
                    category=category,
                    overwrites=overwrites,
                    reason=f'Ticket #{ticket["id"]} handed over by {interaction.user}',
                )
            except (discord.HTTPException, asyncio.TimeoutError) as exc:
                error_detail = type(exc).__name__

            try:
                observed = await guild.fetch_channel(channel.id)
                observed_snapshot = dump(snapshot(observed.overwrites)) if isinstance(observed, discord.TextChannel) else None
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                observed, observed_snapshot = None, None

            target_confirmed = (isinstance(observed, discord.TextChannel)
                                and str(observed.category_id) == str(category.id)
                                and observed_snapshot == planned_snapshot)
            source_confirmed = (isinstance(observed, discord.TextChannel)
                                and _id(observed.category_id) == _id(ticket['category_id'])
                                and observed_snapshot == original_snapshot)
            if not target_confirmed:
                if source_confirmed:
                    await self.bot.db.set_ticket_handover_state(
                        handover_id, 'failed', error=error_detail or 'Discord confirmed the ticket did not move.')
                    return await interaction.followup.send('The handover did not take effect; the ticket category and permissions are unchanged.', ephemeral=True)
                await self.bot.db.set_ticket_handover_state(
                    handover_id, 'uncertain', error=error_detail or 'Could not verify the moved channel and permission state.')
                return await interaction.followup.send(
                    f'Handover #{handover_id} has an uncertain result. Do not repeat it; ask a Manager+ to inspect the channel and `/handover-config status`.',
                    ephemeral=True)

            try:
                await self.bot.db.complete_ticket_handover(
                    handover_id, category_id=category.id, category_baseline=baseline,
                    observed_channel=planned_snapshot)
            except Exception:
                await self.bot.db.set_ticket_handover_state(
                    handover_id, 'uncertain', error='Discord move confirmed, but the database update needs manager review.')
                return await interaction.followup.send(
                    f'The channel moved, but its saved ticket state could not be updated. Handover #{handover_id} needs Manager+ review; do not retry.',
                    ephemeral=True)

            event = await self.bot.db.fetchone('SELECT * FROM ticket_handover_history WHERE id=?', (handover_id,))
            source_category = guild.get_channel(int(ticket['category_id'])) if ticket['category_id'] else None
            embed = handover_embed(
                event,
                source_name=source_category.name if source_category else 'Uncategorised',
                target_name=category.name,
            )
            try:
                notice = await observed.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except (discord.HTTPException, asyncio.TimeoutError):
                await self.bot.db.set_ticket_handover_state(
                    handover_id, 'notice_uncertain', error='Ticket moved; handover notice delivery could not be confirmed.')
                return await interaction.followup.send(
                    f'The ticket moved to **{discord.utils.escape_markdown(category.name)}** and its old claim was released, but the notice may not have posted. Inspect the ticket before reposting; record #{handover_id}.',
                    ephemeral=True)
            try:
                await self.bot.db.set_ticket_handover_state(handover_id, 'complete', message_id=notice.id)
            except Exception:
                return await interaction.followup.send(
                    f'The ticket and handover note were posted, but the history status could not be updated. Manager+ can inspect record #{handover_id}.',
                    ephemeral=True)
            await interaction.followup.send(
                f'Ticket handed over to **{discord.utils.escape_markdown(category.name)}**. Its permissions now follow that category, the ticket owner has access, and the previous claim was released.',
                ephemeral=True)


class HandoverGroup(app_commands.Group):
    def __init__(self, cog):
        super().__init__(name='handover', description='Transfer this open ticket to another staff team')
        self.cog = cog

    @app_commands.command(name='category', description='Hand this support ticket to a configured staff category')
    @app_commands.describe(category='The configured receiving-team ticket category')
    async def category(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        await self.cog.begin_handover(interaction, category)


class HandoverConfigGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='handover-config', description='Configure handover categories and inspect handover records')
        self.bot = bot

    async def _config(self, interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message('This command is for server members.', ephemeral=True)
            return None
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        return cfg

    async def _manager(self, interaction, cfg):
        if not isinstance(interaction.user, discord.Member) or not sensitive_manager(interaction.user, cfg):
            await interaction.response.send_message('Only Manager+ and administrators can change handover settings or inspect private records.', ephemeral=True)
            return False
        return True

    @app_commands.command(name='add', description='Allow a private ticket category as a handover destination')
    async def add(self, interaction: discord.Interaction, category: discord.CategoryChannel):
        cfg = await self._config(interaction)
        if cfg is None or not await self._manager(interaction, cfg):
            return
        if category.guild.id != interaction.guild.id:
            return await interaction.response.send_message('Choose a category in this server.', ephemeral=True)
        test = await self.bot.db.fetchone('SELECT category_id FROM test_ticket_settings WHERE guild_id=?', (str(interaction.guild.id),))
        if str(category.id) in _special_category_ids(cfg, test['category_id'] if test else None):
            return await interaction.response.send_message('Report, winner, manager-only recreation, and test categories cannot be handover destinations.', ephemeral=True)
        try:
            category_ticket_overwrites(interaction.guild, category)
        except ValueError as exc:
            return await interaction.response.send_message(f'That category is not safe for private tickets: {exc}', ephemeral=True)
        bot_member = interaction.guild.me
        destination_permissions = category.permissions_for(bot_member) if bot_member else None
        if not destination_permissions or not (destination_permissions.view_channel and destination_permissions.send_messages
                                                and destination_permissions.embed_links and destination_permissions.read_message_history
                                                and destination_permissions.manage_channels):
            return await interaction.response.send_message('The bot needs View Channel, Send Messages, Embed Links, Read Message History, and Manage Channels in the destination category.', ephemeral=True)
        channels = cfg['channels']
        destinations = channels.setdefault('handover_category_ids', [])
        if str(category.id) not in {str(value) for value in destinations}:
            destinations.append(str(category.id))
            await save_config(self.bot.db, str(interaction.guild.id), cfg)
        await interaction.response.send_message(
            f'**{discord.utils.escape_markdown(category.name)}** is now an allowed handover destination. Its own category permissions will be copied to handed-over tickets.',
            ephemeral=True)

    @app_commands.command(name='remove', description='Remove a category from the handover destinations')
    @app_commands.describe(category_id='Discord category ID; this also removes deleted/missing categories')
    async def remove(self, interaction: discord.Interaction, category_id: app_commands.Range[int, 1]):
        cfg = await self._config(interaction)
        if cfg is None or not await self._manager(interaction, cfg):
            return
        destinations = cfg['channels'].setdefault('handover_category_ids', [])
        before = len(destinations)
        destinations[:] = [str(value) for value in destinations if str(value) != str(category_id)]
        if len(destinations) != before:
            await save_config(self.bot.db, str(interaction.guild.id), cfg)
        category = interaction.guild.get_channel(int(category_id))
        name = discord.utils.escape_markdown(category.name) if isinstance(category, discord.CategoryChannel) else f'category `{category_id}`'
        await interaction.response.send_message(
            f'Removed **{name}** from future handovers. Tickets already there are unchanged.',
            ephemeral=True)

    @app_commands.command(name='list', description='List configured handover categories')
    async def list_categories(self, interaction: discord.Interaction):
        cfg = await self._config(interaction)
        if cfg is None:
            return
        if not isinstance(interaction.user, discord.Member) or not can_manage_ticket(interaction.user, cfg):
            return await interaction.response.send_message('Only configured ticket staff can view handover categories.', ephemeral=True)
        ids = cfg['channels'].get('handover_category_ids', [])
        entries = []
        for value in ids:
            if not str(value).isdigit():
                continue
            category = interaction.guild.get_channel(int(value))
            entries.append(f'• {discord.utils.escape_markdown(category.name)} (`{category.id}`)' if isinstance(category, discord.CategoryChannel)
                           else f'• Missing category (`{value}`) — Manager+ can remove it.')
        await interaction.response.send_message(
            '**Configured handover categories**\n' + ('\n'.join(entries) if entries else 'No handover categories are configured.'),
            ephemeral=True)

    @app_commands.command(name='status', description='List handover operations needing manager inspection')
    async def status(self, interaction: discord.Interaction):
        cfg = await self._config(interaction)
        if cfg is None or not await self._manager(interaction, cfg):
            return
        marks = ','.join('?' for _ in _VISIBLE_UNRESOLVED_STATES)
        rows = await self.bot.db.fetchall(
            f'''SELECT id,ticket_id,channel_id,target_category_id,state,updated_at FROM ticket_handover_history
                WHERE guild_id=? AND state IN ({marks}) ORDER BY id DESC LIMIT 20''',
            (str(interaction.guild.id), *_VISIBLE_UNRESOLVED_STATES))
        if not rows:
            return await interaction.response.send_message('No handover operations need inspection.', ephemeral=True)
        lines = []
        for row in rows:
            channel = interaction.guild.get_channel(int(row['channel_id']))
            target = interaction.guild.get_channel(int(row['target_category_id']))
            channel_text = channel.mention if isinstance(channel, discord.TextChannel) else f"ticket #{row['ticket_id']} (channel unavailable)"
            target_text = discord.utils.escape_markdown(target.name) if isinstance(target, discord.CategoryChannel) else f"missing category {row['target_category_id']}"
            lines.append(f"• Handover #{row['id']} · {channel_text} → **{target_text}** · `{row['state']}`")
        await interaction.response.send_message('**Handover operations for manager inspection**\n' + '\n'.join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve', description='Resolve an interrupted handover after inspecting the ticket')
    @app_commands.describe(
        handover_id='The ID shown by /handover-config status',
        resolution='Choose only after verifying the ticket channel and notice in Discord',
    )
    @app_commands.choices(resolution=[
        app_commands.Choice(name='Confirm no move; release the retry lock', value='no_move'),
        app_commands.Choice(name='Confirm destination; finish and post the handover note', value='moved'),
        app_commands.Choice(name='Confirm the handover note is already visible', value='notice_sent'),
        app_commands.Choice(name='Repost after manually confirming it is absent', value='repost'),
    ])
    async def resolve(self, interaction: discord.Interaction,
                      handover_id: app_commands.Range[int, 1],
                      resolution: app_commands.Choice[str]):
        cfg = await self._config(interaction)
        if cfg is None or not await self._manager(interaction, cfg):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        event = await self.bot.db.fetchone(
            'SELECT * FROM ticket_handover_history WHERE id=? AND guild_id=?',
            (int(handover_id), str(interaction.guild.id)))
        if not event:
            return await interaction.followup.send('No handover record with that ID exists in this server.', ephemeral=True)
        tickets = self.bot.get_cog('Tickets')
        if tickets is None:
            return await interaction.followup.send('Ticket services are unavailable; the record was not changed.', ephemeral=True)
        async with tickets._close_locks.setdefault(int(event['channel_id']), asyncio.Lock()):
            event = await self.bot.db.fetchone(
                'SELECT * FROM ticket_handover_history WHERE id=? AND guild_id=?',
                (int(handover_id), str(interaction.guild.id)))
            if event['state'] not in ('prepared', 'uncertain', 'moved', 'notice_uncertain'):
                return await interaction.followup.send(f"Handover #{handover_id} is already `{event['state']}`; no recovery action is needed.", ephemeral=True)
            channel = interaction.guild.get_channel(int(event['channel_id']))
            if not isinstance(channel, discord.TextChannel):
                try:
                    channel = await interaction.guild.fetch_channel(int(event['channel_id']))
                except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                    return await interaction.followup.send('The ticket channel could not be verified; the handover remains flagged for review.', ephemeral=True)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != interaction.guild.id:
                return await interaction.followup.send('The recorded channel is not a ticket text channel in this server.', ephemeral=True)
            current_snapshot = dump(snapshot(channel.overwrites))
            source_matches = (_id(channel.category_id) == event['source_category_id']
                              and event['before_overwrites'] is not None
                              and current_snapshot == event['before_overwrites'])
            target_matches = (_id(channel.category_id) == event['target_category_id']
                              and event['desired_overwrites'] is not None
                              and current_snapshot == event['desired_overwrites'])
            action = resolution.value
            if action == 'no_move':
                if event['state'] not in ('prepared', 'uncertain') or not source_matches:
                    return await interaction.followup.send('Not resolved: the channel does not exactly match the recorded source category and permissions. Inspect it manually; no record state was changed.', ephemeral=True)
                await self.bot.db.set_ticket_handover_state(
                    event['id'], 'failed', error='Manager verified source category and pre-handover permissions.')
                return await interaction.followup.send(f'Handover #{handover_id} is recorded as failed. You may safely retry the handover.', ephemeral=True)
            if not target_matches:
                return await interaction.followup.send('Not resolved: the channel does not exactly match the recorded destination category and intended permissions. Inspect it manually; no record state was changed.', ephemeral=True)

            if action == 'notice_sent':
                if event['state'] not in ('moved', 'notice_uncertain'):
                    return await interaction.followup.send('Use this only after the ticket move has been recorded and you can see the handover note in the ticket.', ephemeral=True)
                message_id = event['message_id']
                if message_id:
                    try:
                        await channel.fetch_message(int(message_id))
                    except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                        return await interaction.followup.send('The recorded handover note could not be verified. No record state was changed.', ephemeral=True)
                else:
                    found = None
                    try:
                        async for message in channel.history(limit=100):
                            if any(embed.footer.text == f"Handover #{event['id']} · Ticket #{event['ticket_id']}" for embed in message.embeds):
                                found = message
                                break
                    except (discord.Forbidden, discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                        return await interaction.followup.send('Could not check ticket history for the note. Grant Read Message History and try again.', ephemeral=True)
                    if found is None:
                        return await interaction.followup.send('No matching note was found in the latest 100 messages; the record remains flagged. If it is absent, inspect the ticket and choose the explicit repost option.', ephemeral=True)
                    message_id = found.id
                await self.bot.db.set_ticket_handover_state(event['id'], 'complete', message_id=message_id)
                return await interaction.followup.send(f'Handover #{handover_id} is marked complete; its note was verified.', ephemeral=True)

            if event['state'] in ('prepared', 'uncertain'):
                if not event['target_baseline']:
                    return await interaction.followup.send('This older handover has no durable permission snapshot and cannot be recovered automatically. Inspect and repair the ticket manually.', ephemeral=True)
                try:
                    await self.bot.db.complete_ticket_handover(
                        event['id'], category_id=event['target_category_id'],
                        category_baseline=event['target_baseline'], observed_channel=current_snapshot)
                except Exception as exc:
                    await self.bot.db.set_ticket_handover_state(
                        event['id'], 'uncertain', error=f'Manager recovery could not commit ticket state: {type(exc).__name__}')
                    return await interaction.followup.send('Discord shows the destination permissions, but the ticket database could not be reconciled. The record remains flagged; do not retry.', ephemeral=True)
                event = await self.bot.db.fetchone('SELECT * FROM ticket_handover_history WHERE id=?', (event['id'],))

            bot_user_id = getattr(getattr(self.bot, 'user', None), 'id', None)
            if bot_user_id is None:
                return await interaction.followup.send('The bot identity is unavailable; the move is recorded, but the notice was not retried.', ephemeral=True)
            try:
                async for message in channel.history(limit=100):
                    if message.author.id != bot_user_id:
                        continue
                    if any(embed.footer.text == f"Handover #{event['id']} · Ticket #{event['ticket_id']}" for embed in message.embeds):
                        await self.bot.db.set_ticket_handover_state(event['id'], 'complete', message_id=message.id)
                        return await interaction.followup.send('The handover note was already present; the record is now complete.', ephemeral=True)
            except (discord.Forbidden, discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                return await interaction.followup.send('Could not safely check the ticket history for an already-posted note. Grant Read Message History and try again; no duplicate was sent.', ephemeral=True)
            if action == 'repost' and event['state'] != 'notice_uncertain':
                return await interaction.followup.send('The explicit repost option is only for a notice whose delivery was uncertain; no message was sent.', ephemeral=True)
            if action == 'repost' and event['state'] == 'notice_uncertain':
                # Manager explicitly confirmed the notice is absent after
                # inspecting the ticket; this is the only path that may
                # intentionally risk a duplicate after an ambiguous send.
                pass
            elif event['state'] == 'notice_uncertain':
                return await interaction.followup.send('No matching note was found in the latest 100 messages. Inspect the ticket manually, then choose either “note is already visible” or the explicit “repost after confirming it is absent” option.', ephemeral=True)

            target_category = interaction.guild.get_channel(int(event['target_category_id']))
            source_category = interaction.guild.get_channel(int(event['source_category_id'])) if event['source_category_id'] else None
            embed = handover_embed(event,
                                   source_name=source_category.name if isinstance(source_category, discord.CategoryChannel) else 'Uncategorised',
                                   target_name=target_category.name if isinstance(target_category, discord.CategoryChannel) else f"Category {event['target_category_id']}")
            try:
                notice = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                await self.bot.db.set_ticket_handover_state(event['id'], 'complete', message_id=notice.id)
            except (discord.HTTPException, asyncio.TimeoutError):
                await self.bot.db.set_ticket_handover_state(event['id'], 'notice_uncertain', error='Manager recovery could not confirm notice delivery.')
                return await interaction.followup.send('The move is recorded, but the handover note could not be confirmed. Inspect the ticket before retrying this recovery.', ephemeral=True)
            await interaction.followup.send(f'Handover #{handover_id} is complete; the note was posted in the ticket.', ephemeral=True)

    @app_commands.command(name='view', description='Privately view a saved handover record')
    async def view(self, interaction: discord.Interaction, handover_id: app_commands.Range[int, 1]):
        cfg = await self._config(interaction)
        if cfg is None or not await self._manager(interaction, cfg):
            return
        row = await self.bot.db.fetchone('SELECT * FROM ticket_handover_history WHERE id=? AND guild_id=?',
                                         (int(handover_id), str(interaction.guild.id)))
        if not row:
            return await interaction.response.send_message('No handover record with that ID exists in this server.', ephemeral=True)
        reason = discord.utils.escape_mentions(row['reason'])
        info = discord.utils.escape_mentions(row['info'])
        embed = discord.Embed(title=f"Handover #{row['id']} · Ticket #{row['ticket_id']}", color=0x120F24)
        embed.add_field(name='Reason', value=reason[:1024], inline=False)
        embed.add_field(name='Receiving-team notes', value=info[:1024], inline=False)
        embed.add_field(name='State', value=row['state'], inline=True)
        embed.add_field(name='Actor', value=f"<@{row['actor_id']}>", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
