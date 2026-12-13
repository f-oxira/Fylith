"""Best-effort, manager-only replay of locally saved ticket transcripts.

The legacy plain text format is not an authenticated message archive. Header
parsing is necessarily best effort; replayed messages are labelled as copies.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
from pathlib import Path

import discord

from core.checks import manager_plus_roles
from core.config_store import load_config
from core.database import now_iso

log = logging.getLogger('tickets.restore')
HEADER = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.+?) \((\d{1,20})\): ?(.*)$')
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024
CHUNK = 900


def parse_transcript(text):
    """Keep all body text, interpreting legacy lines as best-effort headers."""
    lines = text.splitlines(keepends=True)
    if lines and lines[0].strip('=\r\n ') == '':
        separators = [i for i, line in enumerate(lines) if line.strip('=\r\n ') == '']
        if len(separators) >= 2:
            lines = lines[separators[1] + 1:]
            if lines and not lines[0].strip():
                lines = lines[1:]
        if len(lines) >= 3 and lines[-2].strip() == 'END OF TRANSCRIPT' and lines[-1].strip('=\r\n ') == '':
            lines = lines[:-3]
    entries = []
    current = None
    for line in lines:
        m = HEADER.match(line.rstrip('\r\n'))
        if m:
            if current is not None:
                entries.append(current)
            current = {'timestamp': m.group(1), 'name': m.group(2), 'user_id': m.group(3), 'body': m.group(4) + ('\n' if line.endswith('\n') else '')}
        else:
            if current is None:
                current = {'timestamp': 'Unknown', 'name': 'Unknown author', 'user_id': None, 'body': ''}
            current['body'] += line
    if current is not None:
        entries.append(current)
    result = []
    for entry in entries:
        body = entry['body'].rstrip('\r\n') or '(No text recorded)'
        for start in range(0, len(body), CHUNK):
            part = dict(entry)
            part['body'] = body[start:start + CHUNK]
            result.append(part)
    return result


def validate_private_channel(guild, channel, cfg):
    """Reject channels with explicit non-manager access; admins bypass denies."""
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
        raise RuntimeError('Cannot verify the replacement channel.')
    managers = manager_plus_roles(guild, cfg)
    manager_ids = {r.id for r in managers}
    if guild.me is None or not managers or guild.default_role.id in manager_ids:
        raise RuntimeError('Cannot verify the Manager-only roles or bot access.')
    if channel.permissions_for(guild.default_role).view_channel:
        raise RuntimeError('The ticket is visible to @everyone.')
    perms = channel.permissions_for(guild.me)
    if not all(getattr(perms, name, False) for name in ('view_channel','manage_webhooks','read_message_history','send_messages','embed_links')):
        raise RuntimeError('The bot needs View Channel, Send Messages, Embed Links, Read Message History and Manage Webhooks.')
    for target, overwrite in channel.overwrites.items():
        if overwrite.view_channel is not True:
            continue
        if isinstance(target, discord.Role):
            if target.id not in manager_ids and not target.permissions.administrator:
                raise RuntimeError('A non-manager role can view this channel.')
        elif isinstance(target, discord.Member):
            if target.id not in (guild.me.id, guild.owner_id) and not target.guild_permissions.administrator and not any(r.id in manager_ids for r in target.roles):
                raise RuntimeError('A non-manager member can view this channel.')
        else:
            raise RuntimeError('Cannot verify a channel permission overwrite.')


def safe_username(name):
    # The name is explicitly labelled as a restored copy, not a live user.
    name = re.sub(r'[\r\n\x00-\x1f]+', ' ', str(name)).strip()
    name = discord.utils.escape_mentions(name)
    if not name or 'discord' in name.casefold() or 'clyde' in name.casefold():
        name = 'Recorded user'
    return ('Restored · ' + name)[:80]


async def _read_transcript(storage, ticket_id):
    path = Path(storage.local_dir) / 'transcripts' / f'ticket-{int(ticket_id)}.txt'
    def read():
        with path.open('rb') as f:
            data = f.read(MAX_TRANSCRIPT_BYTES + 1)
        if len(data) > MAX_TRANSCRIPT_BYTES:
            raise ValueError('The transcript is too large for automatic restoration.')
        return data
    data = await asyncio.to_thread(read)
    return data.decode('utf-8'), hashlib.sha256(data).hexdigest()


async def restore_history(cog, guild, channel_id, ticket_id):
    """Restore once, persisting before every send; never blindly retry an uncertain send."""
    db = cog.db
    lock = cog._close_locks.setdefault(int(channel_id), asyncio.Lock())
    async with lock:
        row = await db.fetchone('SELECT * FROM tickets WHERE guild_id=? AND id=? AND channel_id=?', (str(guild.id), int(ticket_id), str(channel_id)))
        if not row or row['status'] != 'open' or not row['reopened_manager_only']:
            raise RuntimeError('Only an open Manager-only replacement can restore history.')
        text, digest = await _read_transcript(cog.bot.storage, ticket_id)
        parts = parse_transcript(text)
        if not parts:
            raise RuntimeError('The saved transcript has no recorded messages.')
        channel = await guild.fetch_channel(int(channel_id))
        cfg = await load_config(db, str(guild.id))
        validate_private_channel(guild, channel, cfg)
        await db.execute("INSERT OR IGNORE INTO ticket_restore_jobs(ticket_id,guild_id,channel_id,transcript_hash,nonce,next_part,state,updated_at) VALUES(?,?,?,?,?,0,'ready',?)",(int(ticket_id),str(guild.id),str(channel_id),digest,secrets.token_hex(8),now_iso()))
        job = await db.fetchone('SELECT * FROM ticket_restore_jobs WHERE ticket_id=? AND channel_id=?',(int(ticket_id),str(channel_id)))
        if job['transcript_hash'] != digest:
            raise RuntimeError('The saved transcript changed since restoration began; manual review is required.')
        if job['state'] not in ('ready', 'pending', 'done') or not isinstance(job['next_part'], int) or not 0 <= job['next_part'] <= len(parts):
            raise RuntimeError('The saved restoration progress is invalid; manual review is required.')
        if job['state'] == 'pending' and (job['next_part'] >= len(parts) or not str(job['pending_webhook_id'] or '').isdigit()):
            raise RuntimeError('The pending restoration record is invalid; manual review is required.')
        if job['state'] == 'done' and job['next_part'] != len(parts):
            raise RuntimeError('The completed restoration record is inconsistent; manual review is required.')
        if job['state'] == 'done':
            # A previous cleanup may have failed or the process may have stopped.
            hooks = await channel.webhooks()
            named = [w for w in hooks if w.name == f"ticket-restore-{job['nonce']}"]
            if any(getattr(getattr(w, 'user', None), 'id', None) != guild.me.id for w in named):
                return 'History was already restored; a similarly named webhook needs manual ownership review.'
            try:
                for old_hook in named:
                    await old_hook.delete(reason=f'Clean up transcript restoration for ticket #{ticket_id}')
            except Exception:
                log.warning('Could not remove leftover restoration webhook for ticket %s', ticket_id)
                return 'History was already restored, but a temporary webhook needs manual cleanup in channel integrations.'
            return 'This transcript was already restored in this channel.'
        if job['state'] == 'pending':
            ref = f"restore:{job['nonce']}:{job['next_part']}"
            matches = []
            async for message in channel.history(limit=None):
                if getattr(message, 'webhook_id', None) != int(job['pending_webhook_id']):
                    continue
                if any(getattr(getattr(e,'footer',None),'text',None) == ref for e in message.embeds):
                    matches.append(message)
            if len(matches) != 1:
                raise RuntimeError(f'An earlier send is uncertain (reference {ref}). Check the channel and use /ticket resolve-restore before resuming.')
            await db.execute("UPDATE ticket_restore_jobs SET next_part=next_part+1,state='ready',pending_webhook_id=NULL,updated_at=? WHERE ticket_id=? AND channel_id=? AND state='pending'",(now_iso(),int(ticket_id),str(channel_id)))
            job = await db.fetchone('SELECT * FROM ticket_restore_jobs WHERE ticket_id=? AND channel_id=?',(int(ticket_id),str(channel_id)))
        if job['next_part'] > len(parts):
            raise RuntimeError('The saved restoration progress is invalid.')
        if job['next_part'] == len(parts):
            await db.execute("UPDATE ticket_restore_jobs SET state='done',updated_at=? WHERE ticket_id=? AND channel_id=?",(now_iso(),int(ticket_id),str(channel_id)))
            # A crash may have left the webhook in place; the next invocation
            # of the command will clean up any owned webhook with this name.
            return 'The saved transcript was restored as labelled copies. Run /ticket restore-history again to check temporary webhook cleanup.'
        name = f"ticket-restore-{job['nonce']}"
        hooks = await channel.webhooks()
        matching = [w for w in hooks if w.name == name]
        if len(matching) > 1 or (matching and getattr(getattr(matching[0],'user',None),'id',None) != guild.me.id):
            raise RuntimeError('The restoration webhook needs manual ownership review.')
        hook = matching[0] if matching else await channel.create_webhook(name=name,reason=f'Restore saved transcript for ticket #{ticket_id}')
        if not hook.token:
            raise RuntimeError('Cannot use the restoration webhook; review server webhook permissions.')
        cleanup_failed = False
        try:
            for index in range(job['next_part'], len(parts)):
                if getattr(getattr(cog.bot,'runtime',None),'emergency',False):
                    raise RuntimeError('Restoration paused during emergency mode.')
                # Verify freshly fetched permissions before exposing each part.
                channel = await guild.fetch_channel(int(channel_id))
                cfg = await load_config(db, str(guild.id))
                validate_private_channel(guild, channel, cfg)
                part = parts[index]
                ref = f"restore:{job['nonce']}:{index}"
                embed = discord.Embed(description=f"Restored copy · author and time are unverified\nRecorded time: {part['timestamp']} UTC",color=0x747f8d)
                embed.set_footer(text=ref)
                kwargs = {'username':safe_username(part['name']), 'embed':embed, 'allowed_mentions':discord.AllowedMentions.none(), 'wait':True}
                member = guild.get_member(int(part['user_id'])) if part['user_id'] else None
                if member is not None and getattr(member,'display_avatar',None):
                    kwargs['avatar_url'] = str(member.display_avatar.url)
                changed = await db.execute_changed("UPDATE ticket_restore_jobs SET state='pending',pending_webhook_id=?,updated_at=? WHERE ticket_id=? AND channel_id=? AND state='ready' AND next_part=?",(str(hook.id),now_iso(),int(ticket_id),str(channel_id),index))
                if changed != 1:
                    raise RuntimeError('Restoration progress changed; no message was sent.')
                await hook.send(part['body'], **kwargs)
                changed = await db.execute_changed("UPDATE ticket_restore_jobs SET next_part=next_part+1,state='ready',pending_webhook_id=NULL,updated_at=? WHERE ticket_id=? AND channel_id=? AND state='pending' AND next_part=?",(now_iso(),int(ticket_id),str(channel_id),index))
                if changed != 1:
                    raise RuntimeError('Could not confirm restoration progress; manual review is required.')
            await db.execute("UPDATE ticket_restore_jobs SET state='done',updated_at=? WHERE ticket_id=? AND channel_id=? AND state='ready'",(now_iso(),int(ticket_id),str(channel_id)))
        finally:
            try:
                await hook.delete(reason=f'Transcript restoration finished or paused for ticket #{ticket_id}')
            except Exception:
                cleanup_failed = True
                log.warning('Could not remove temporary restoration webhook for ticket %s',ticket_id)
        result = 'The saved transcript was restored as labelled copies. Attachment links may no longer work.'
        if cleanup_failed:
            result += ' The temporary webhook could not be removed; check channel integrations or run /ticket restore-history again.'
        return result
