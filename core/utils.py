"""Shared utilities: timestamps, channel names, transcripts, embeds."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Iterable, Optional

import discord

from core.database import now_iso

_SANITIZE_RE = re.compile(r"[^a-z0-9-_]+")
_SLUG_RE = re.compile(r"-{2,}")


def now_epoch() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def fmt_duration(seconds: int) -> str:
    seconds = int(seconds)
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if seconds and not parts:
        parts.append(f"{seconds}s")
    return " ".join(parts) if parts else "0s"


def sanitize_channel_name(text: str, fallback: str = "ticket") -> str:
    text = (text or "").strip().lower()
    text = _SANITIZE_RE.sub("-", text)
    text = _SLUG_RE.sub("-", text).strip("-")
    return (text[:30] or fallback).strip("-") or fallback


async def unique_channel_name(guild: discord.Guild, base: str) -> str:
    """Return `base` or base-N, guaranteed unique among guild channels."""
    base = sanitize_channel_name(base, "ticket")
    existing = {c.name for c in guild.channels}
    if base not in existing:
        return base
    i = 2
    while f"{base}-{i}" in existing:
        i += 1
    return f"{base}-{i}"


async def build_transcript(
    ticket, channel: discord.TextChannel, messages: Iterable[discord.Message]
) -> str:
    """Render the full conversation of a ticket into a text transcript."""
    lines = [
        "=================================================",
        f"TRANSCRIPT - Ticket #{ticket['id']}",
        f"Type: {ticket['ticket_type']}",
        f"Created by: {ticket['creator_id']} ({ticket['created_at']})",
        f"Channel: {channel.name} ({channel.id})",
        f"Generated: {now_iso()}",
        "=================================================",
        "",
    ]
    count = 0
    me_id = channel.guild.me.id if channel.guild.me is not None else None
    for m in messages:
        if m.author.bot and m.author.id != me_id and m.content.startswith("/"):
            continue  # skip unimportant bot chatter
        count += 1
        lines.append(
            f"[{m.created_at.strftime('%Y-%m-%d %H:%M:%S')}] "
            f"{m.author.display_name} ({m.author.id}): {m.clean_content}"
        )
        if m.attachments:
            for att in m.attachments:
                lines.append(f"    📎 Attachment: {att.url}")
        lines.append("")
        for embed in m.embeds:
            if embed.title:
                lines.append(f"    Embed title: {embed.title}")
            if embed.description:
                lines.append(f"    Embed description: {embed.description}")
            for field in embed.fields:
                lines.append(f"    Embed field: {field.name}: {field.value}")
    lines.append("=================================================")
    lines.append("END OF TRANSCRIPT")
    return "\n".join(lines)


def ticket_embed(title: str, description: str, color: int = 0x3498db) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color)
    return embed
