"""Event logging service: sends embeds to the configured log channel and
records events in the local database."""
from __future__ import annotations

import logging
from typing import Optional

import discord
from discord.ext import commands

from core.config_store import load_config
from core.database import Database, now_iso

log = logging.getLogger("bot.logging")

EVENT_LABELS = {
    "ticket_created": "🎫 Ticket Created",
    "ticket_closed": "🔒 Ticket Closed",
    "transcript_generated": "📄 Transcript Generated",
    "transcript_delivered": "✉️ Transcript Delivered",
    "giveaway_created": "🎁 Giveaway Created",
    "giveaway_completed": "✅ Giveaway Completed",
    "giveaway_rerolled": "🔁 Giveaway Rerolled",
    "winner_ticket_created": "🎟️ Winner Ticket Created",
    "blacklist_added": "🚫 Blacklist Added",
    "blacklist_removed": "✅ Blacklist Removed",
    "config_changed": "⚙️ Configuration Changed",
    "permission_changed": "🔐 Permission Changed",
}

# Event -> default channel config key
EVENT_CHANNEL_KEYS = {
    "ticket_created": "ticket_created_log_channel_id",
    "ticket_closed": "ticket_log_channel_id",
    "transcript_generated": "transcript_channel_id",
    "transcript_delivered": "ticket_log_channel_id",
    "giveaway_created": "giveaway_log_channel_id",
    "giveaway_completed": "giveaway_log_channel_id",
    "giveaway_rerolled": "giveaway_log_channel_id",
    "winner_ticket_created": "winner_ticket_log_channel_id",
    "blacklist_added": "blacklists_log_channel_id",
    "blacklist_removed": "blacklists_log_channel_id",
    "config_changed": "ticket_log_channel_id",
    "permission_changed": "ticket_log_channel_id",
}


class LogService(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db: Database = bot.db

    async def log_event(
        self,
        guild: discord.Guild,
        event: str,
        message: str,
        channel_id: Optional[str] = None,
        fields: Optional[list[tuple[str, str]]] = None,
        actor_id: Optional[str] = None,
        activity_kind: Optional[str] = None,
        ticket_id: Optional[int] = None,
    ) -> None:
        """Log an event: DB record + embed in the configured channel."""
        try:
            cfg = await load_config(self.db, str(guild.id))
            enabled = cfg["logs"].get("enabled", {})
            if not enabled.get(event, True):
                return

            target_id = channel_id
            if not target_id:
                key = EVENT_CHANNEL_KEYS.get(event)
                if key:
                    if key == "blacklists_log_channel_id":
                        target_id = cfg["blacklists"].get("log_channel_id")
                    elif key == "transcript_channel_id":
                        target_id = cfg["channels"].get("transcript_channel_id")
                    elif key in ("ticket_log_channel_id", "ticket_created_log_channel_id", "giveaway_log_channel_id", "winner_ticket_log_channel_id"):
                        target_id = cfg["channels"].get(key)
                    else:
                        target_id = None

            if event == 'ticket_created' and (not target_id or str(target_id) == str(cfg['channels'].get('ticket_log_channel_id'))):
                log.warning('Ticket creation log channel is missing or shared with closure logs; configure a separate channel')
                target_id = None
            elif event == 'winner_ticket_created' and (not target_id or str(target_id) == str(cfg['channels'].get('giveaway_log_channel_id'))):
                log.warning('Winner ticket log channel is missing or shared with giveaway logs; configure a separate channel')
                target_id = None
            elif not target_id:
                target_id = cfg["logs"].get("channel_id")
            if target_id:
                try:
                    channel = guild.get_channel(int(target_id))
                    if channel is None:
                        channel = await guild.fetch_channel(int(target_id))
                    if channel is not None and channel.permissions_for(guild.me).send_messages:
                        embed = discord.Embed(
                            title=EVENT_LABELS.get(event, event),
                            description=message[:4000],
                            color=0x5865f2,
                            timestamp=discord.utils.utcnow(),
                        )
                        if actor_id and activity_kind == 'ticket' and ticket_id is not None:
                            stat = await self.db.ticket_action_stats(str(guild.id),ticket_id,'created' if event == 'ticket_created' else 'closed')
                            embed.add_field(name='Opened by' if event == 'ticket_created' else 'Closed by', value=f'<@{actor_id}>', inline=True)
                            embed.add_field(name='ID', value=str(actor_id), inline=True)
                            if stat:
                                embed.add_field(name='Ticket actions this week', value=str(stat['weekly']), inline=True)
                                embed.add_field(name='Total ticket actions', value=str(stat['total']), inline=True)
                        elif actor_id and activity_kind == 'giveaway':
                            rows = await self.db.staff_activity(str(guild.id), str(guild.me.id))
                            stat = next((r for r in rows if r['user_id'] == str(actor_id)), None)
                            embed.add_field(name='Host', value=f'<@{actor_id}>', inline=True)
                            embed.add_field(name='ID', value=str(actor_id), inline=True)
                            embed.add_field(name='Giveaways hosted this week', value=str(stat['weekly_giveaways'] if stat else 0), inline=True)
                            embed.add_field(name='Total giveaways hosted', value=str(stat['total_giveaways'] if stat else 0), inline=True)
                        for name, value in (fields or []):
                            embed.add_field(name=name, value=value[:1024], inline=False)
                        embed.set_footer(text=f"{guild.name} · {guild.id}")
                        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                except (discord.HTTPException, discord.Forbidden, ValueError) as exc:
                    log.warning("Failed to send %s log to channel %s: %s", event, target_id, exc)

            await self.db.execute(
                "INSERT INTO event_logs (guild_id, event, message, created_at) VALUES (?, ?, ?, ?)",
                (str(guild.id), event, message[:2000], now_iso()),
            )
        except Exception as exc:  # noqa: BLE001
            log.error("log_event failed for %s: %s", event, exc)
