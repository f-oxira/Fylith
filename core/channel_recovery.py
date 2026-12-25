"""Safely locate channels created by an interrupted operation.

Do not use the guild cache for this check: it may be incomplete. Older
versions of discord.py reject a whole REST channel listing if Discord adds a
new channel type. In that case examine the complete raw REST response and
fetch any exact marker matches individually, failing closed on ambiguity.
"""
from __future__ import annotations

import discord


async def find_marked_channels(guild, marker: str):
    try:
        channels = await guild.fetch_channels()
    except discord.InvalidData:
        # discord.py's own Guild.fetch_channels uses this same REST method.
        # It is an internal API, so missing/incompatible implementations must
        # raise and stop recovery, not fall back to an incomplete cache.
        data = await guild._state.http.get_all_guild_channels(guild.id)
        if not isinstance(data, list):
            raise discord.InvalidData('Invalid recovery channel listing')
        matches = []
        seen = set()
        for item in data:
            if not isinstance(item, dict) or type(item.get('type')) is not int:
                raise discord.InvalidData('Invalid channel in recovery listing')
            # Guild text and announcement channels can hold ticket markers.
            # If the API omits their topics, we cannot exclude a match safely.
            if item['type'] in (0, 5) and 'topic' not in item:
                raise discord.InvalidData('Text channel topic missing from recovery listing')
            if item.get('topic') != marker:
                continue
            if item['type'] not in (0, 5):
                raise discord.InvalidData('Recovery marker found on unsupported channel type')
            try:
                channel_id = int(item['id'])
            except (KeyError, ValueError, TypeError):
                raise discord.InvalidData('Invalid recovery channel ID') from None
            if channel_id in seen:
                raise discord.InvalidData('Duplicate channel in recovery listing')
            seen.add(channel_id)
            channel = await guild.fetch_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id or channel.topic != marker:
                raise discord.InvalidData('Recovery channel changed or cannot be verified')
            matches.append(channel)
        return matches
    return [channel for channel in channels if getattr(channel, 'topic', None) == marker]
