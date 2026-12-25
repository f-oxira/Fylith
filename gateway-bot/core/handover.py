"""Permission and message helpers for staff ticket handovers."""
from __future__ import annotations

import discord

from core.branding import EMBED_BRAND_PURPLE
from core.category_refresh import snapshot
from core.ticket_permissions import category_ticket_overwrites, grant_ticket_access


OWNER_TICKET_PERMISSIONS = {
    'view_channel': True,
    'send_messages': True,
    'add_reactions': True,
    'embed_links': True,
    'attach_files': True,
    'read_message_history': True,
}
BOT_TICKET_PERMISSIONS = {
    'view_channel': True,
    'send_messages': True,
    'read_message_history': True,
    'embed_links': True,
    'attach_files': True,
}


def handover_permission_plan(guild, category, owner, bot_member):
    """Clone destination category access, then restore the ticket owner and bot.

    Ticket channels intentionally cannot be literally permission-synced after
    handover because the owner needs an individual overwrite. The resulting
    channel mirrors the destination category plus the owner and bot grants.
    """
    inherited = category_ticket_overwrites(guild, category)
    baseline = snapshot(inherited)
    target = dict(inherited)
    grant_ticket_access(target, owner, **OWNER_TICKET_PERMISSIONS)
    grant_ticket_access(target, bot_member, **BOT_TICKET_PERMISSIONS)
    if len(target) > 100:
        raise ValueError('The destination category has too many overwrites to restore ticket access safely.')
    return target, baseline


def handover_embed(event, *, source_name: str, target_name: str) -> discord.Embed:
    """Build the in-ticket handover note without allowing user-supplied pings."""
    reason = discord.utils.escape_mentions(str(event['reason']))
    info = discord.utils.escape_mentions(str(event['info']))
    source = discord.utils.escape_markdown(str(source_name or 'Uncategorised'))
    target = discord.utils.escape_markdown(str(target_name))
    embed = discord.Embed(
        title=f'Ticket handed over to {target}'[:256],
        description=f'**Reason**\n{reason}\n\n**Information for the receiving team**\n{info}',
        color=EMBED_BRAND_PURPLE,
    )
    embed.add_field(name='From', value=source[:1024], inline=True)
    embed.add_field(name='To', value=target[:1024], inline=True)
    embed.add_field(name='Handed over by', value=f'<@{event["actor_id"]}>', inline=False)
    embed.set_footer(text=f'Handover #{event["id"]} · Ticket #{event["ticket_id"]}')
    return embed
