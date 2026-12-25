"""Giveaway system.

* /gwcreate — create giveaways (role-restricted)
* /gw reroll /gw end /gw info
* Automatic winner selection when the giveaway ends
* Automatic winner tickets — one ticket PER winner
* Separate giveaway blacklist: /gw blacklist add|remove|list|check
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.branding import EMBED_BRAND_PURPLE
from core.ticket_permissions import category_ticket_overwrites, grant_ticket_access
from core.category_refresh import snapshot as category_overwrite_snapshot, dump as dump_category_snapshot
from core.checks import is_owner_or_admin, member_has_any_role, manager_plus_roles, is_operator, is_high_staff_plus, is_manager_plus, winner_high_roles
from core.config_store import load_config, save_config
from core.channel_recovery import find_marked_channels
from core.database import Database, now_epoch, now_iso
from core.blacklists import blocked_by_role, update_role, view as view_blacklist, notify_user
from core.interaction_errors import SafeView
from core.utils import fmt_duration, sanitize_channel_name, unique_channel_name
from cogs.tickets import (
    TICKET_TYPE_WINNER,
    STATUS_CLOSED,
    STATUS_OPEN,
    OpenTicketView,
    Tickets,
)

log = logging.getLogger("giveaways")

ENTRY_EMOJI = "🎟️"


def winner_allowed_mentions(user_ids):
    """Allow each selected user once, even when host and winner are identical."""
    ids = dict.fromkeys(int(uid) for uid in user_ids)
    return discord.AllowedMentions(everyone=False, roles=False,
        users=[discord.Object(id=uid) for uid in ids], replied_user=False)



def parse_duration(value: str) -> int:
    """Return seconds. Bare numbers mean minutes; accept s, m, h and d suffixes."""
    match = re.fullmatch(r'\s*(\d+)\s*([smhd]?)\s*', str(value), re.IGNORECASE)
    if not match:
        raise ValueError('Use a duration such as 6m, 2h or 1d.')
    seconds = int(match.group(1)) * {'s': 1, 'm': 60, 'h': 3600, 'd': 86400, '': 60}[match.group(2).lower()]
    if seconds < 60 or seconds > 365 * 86400:
        raise ValueError('Duration must be between 1 minute and 365 days.')
    return seconds


class GiveawayEntryView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    async def change_entry(self, interaction, entering):
        cog = self.bot.get_cog('Giveaways')
        if interaction.guild is None or interaction.message is None:
            return await interaction.response.send_message('This giveaway is unavailable.', ephemeral=True)
        gw = await cog.db.get_giveaway_by_message(interaction.message.id)
        if gw is None or str(gw['guild_id']) != str(interaction.guild.id) or gw['status'] != 'active' or (gw['ends_at_epoch'] and gw['ends_at_epoch'] <= now_epoch()):
            return await interaction.response.send_message('This giveaway has ended or is unavailable.', ephemeral=True)
        if entering and await cog._is_giveaway_blacklisted(str(interaction.guild.id), str(interaction.user.id)):
            return await interaction.response.send_message('You are blacklisted from this action.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with cog._giveaway_locks.setdefault(int(gw['id']), asyncio.Lock()):
            changed = await cog.db.update_participant(int(gw['id']), str(interaction.user.id), entering)
        message = ('You entered the giveaway.' if entering else 'You left the giveaway.') if changed else ('You are already entered, or the giveaway has ended.' if entering else 'You were not entered, or the giveaway has ended.')
        await interaction.followup.send(message, ephemeral=True)
        if changed:
            await cog.refresh_entry_count(int(gw['id']), interaction.message)

    @discord.ui.button(label='Enter Giveaway', style=discord.ButtonStyle.success, emoji='🎟️', custom_id='giveaway:enter')
    async def enter(self, interaction, button):
        await self.change_entry(interaction, True)

    @discord.ui.button(label='Leave Giveaway', style=discord.ButtonStyle.secondary, custom_id='giveaway:leave')
    async def leave(self, interaction, button):
        await self.change_entry(interaction, False)


class GiveawayPreview(SafeView):
    def __init__(self, cog, user_id, prize, duration, winners, channel, requirements, start_after=None):
        super().__init__(timeout=300)
        self.cog, self.user_id = cog, user_id
        self.prize, self.duration, self.winners, self.channel, self.requirements = prize, duration, winners, channel, requirements
        self.start_after=start_after
        self.used = False

    @discord.ui.button(label='Post Giveaway', style=discord.ButtonStyle.success)
    async def post(self, interaction, button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message('Only the person who created this preview can confirm it.', ephemeral=True)
        if self.used:
            return await interaction.response.send_message('This preview has already been used.', ephemeral=True)
        self.used = True
        self.stop()
        await self.cog.create_giveaway(interaction, self.prize, self.duration, self.winners, self.channel, self.requirements, confirmed=True, start_after=self.start_after)

    @discord.ui.button(label='Cancel', style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message('Only the preview creator can cancel it.', ephemeral=True)
        self.used = True
        self.stop()
        await interaction.response.edit_message(content='Giveaway cancelled.', embed=None, view=None)


class GiveawayEditPreview(SafeView):
    def __init__(self,cog,owner,guild_id,scope,identifier,expected,changes):
        super().__init__(timeout=300)
        self.cog=cog;self.owner=owner;self.guild_id=guild_id;self.scope=scope;self.identifier=identifier
        self.expected=expected;self.changes=changes;self.used=False
    @discord.ui.button(label='Confirm edit',style=discord.ButtonStyle.success)
    async def confirm(self,interaction,button):
        if interaction.user.id!=self.owner: return await interaction.response.send_message('Only the requester can confirm.',ephemeral=True)
        if self.used: return await interaction.response.send_message('This preview was already used.',ephemeral=True)
        self.used=True
        await self.cog.apply_giveaway_edit(interaction,self)
        self.stop()
    @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if interaction.user.id!=self.owner: return await interaction.response.send_message('Only the requester can cancel.',ephemeral=True)
        self.used=True
        await interaction.response.edit_message(content='Giveaway edit cancelled.',embed=None,view=None)
        self.stop()

class Giveaways(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db: Database = bot.db
        self._loop_task: Optional[asyncio.Task] = None
        self._giveaway_locks: dict[int, asyncio.Lock] = {}
        self._winner_locks: dict[int, asyncio.Lock] = {}
        self._category_locks: dict[int, asyncio.Lock] = {}
        self._winner_control_retry: dict[tuple[int,int], float] = {}
        self._winner_control_checked: set[tuple[int,int]] = set()
        self._winner_reconciliation_log: dict[tuple[int,str], float] = {}
        self._winner_reconciliation_retry: dict[tuple[int,str], float] = {}

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def cog_load(self):
        self._loop_task = asyncio.create_task(self._giveaway_loop())

    async def cog_unload(self):
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass

    async def _giveaway_loop(self):
        """Background loop: completes expired giveaways, recovers after restarts."""
        while True:
            try:
                await asyncio.sleep(15)
                if getattr(getattr(self.bot, 'runtime', None), 'emergency', False):
                    continue
                await self.start_scheduled_giveaways()
                await self.check_active_giveaways()
                await self.recover_completed_winner_tickets()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.error("Giveaway loop error: %s", exc)
                await asyncio.sleep(30)

    # ------------------------------------------------------------------ #
    # Permission helpers
    # ------------------------------------------------------------------ #
    def _can_manage(self, member: discord.Member, cfg: dict, kind: str) -> bool:
        """kind: creator | manager | reroll | end | blacklist_manager"""
        if kind == "blacklist_manager":
            return is_high_staff_plus(member, cfg)
        if is_manager_plus(member, cfg):
            return True
        roles = cfg["roles"]
        allowed = roles.get("manager_role_ids", []) + roles.get("giveaway_manager_role_ids", [])
        allowed += roles.get(f"giveaway_{kind}_role_ids", [])
        return member_has_any_role(member, allowed)

    # ------------------------------------------------------------------ #
    # Blacklist helpers
    # ------------------------------------------------------------------ #
    async def _is_giveaway_blacklisted(self, guild_id: str, user_id: str) -> bool:
        row = await self.db.fetchone(
            "SELECT 1 FROM giveaway_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(guild_id), str(user_id)),
        )
        if row:
            return True
        roles = await self.db.fetchone("SELECT 1 FROM role_blacklist WHERE guild_id=? AND system='giveaway' LIMIT 1", (str(guild_id),))
        if not roles:
            return False
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            return True
        member = guild.get_member(int(user_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(user_id))
            except discord.HTTPException:
                return True
        return await blocked_by_role(self.db, guild_id, 'giveaway', member)

    # ------------------------------------------------------------------ #
    async def refresh_entry_count(self, giveaway_id: int, message=None):
        # Serialise edits with completion and read the latest database state, so
        # concurrent entries cannot publish stale counts or reopen an ended post.
        async with self._giveaway_locks.setdefault(giveaway_id, asyncio.Lock()):
            gw = await self.db.get_giveaway_by_id(giveaway_id)
            if not gw or gw['status'] != 'active':
                return
            try:
                if message is None:
                    channel = self.bot.get_channel(int(gw['channel_id'])) or await self.bot.fetch_channel(int(gw['channel_id']))
                    message = await channel.fetch_message(int(gw['message_id']))
                if not message.embeds:
                    return
                embed = message.embeds[0].copy()
                embed.set_footer(text=f"Host: {gw['host_name']} · Giveaway ID: #{gw['id']}")
                count = str(len(json.loads(gw['participants'] or '[]')))
                index = next((i for i, f in enumerate(embed.fields) if f.name == 'Entries'), None)
                if index is None:
                    embed.add_field(name='Entries', value=count, inline=True)
                else:
                    embed.set_field_at(index, name='Entries', value=count, inline=True)
                await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception('Could not refresh entry count for giveaway %s', giveaway_id)

    # Winner ticket creation (idempotent, retry-safe)
    # ------------------------------------------------------------------ #
    async def create_winner_ticket(self, guild: discord.Guild, gw: dict, winner_id: str, cfg: dict) -> Optional[str]:
        """Serialize winner creation; a durable reservation prevents blind retries."""
        lock = self._winner_locks.setdefault(int(gw["id"]), asyncio.Lock())
        async with lock:
            return await self._create_winner_ticket_locked(guild, gw, winner_id, cfg)

    async def _create_winner_ticket_locked(self, guild, gw, winner_id, cfg):
        reserved = False
        request_started = False
        try:
            fresh = await self.db.get_giveaway_by_id(int(gw["id"]))
            winner_tickets = json.loads(fresh["winner_tickets"] or "{}")
            if winner_id in winner_tickets:
                # Duplicate prevention — already has a ticket for this giveaway
                log.info("Skipping duplicate winner ticket for %s (giveaway %s)", winner_id, gw["id"])
                return winner_tickets[winner_id].get("channel_id")

            # Reserve before sending the non-idempotent create request. If an
            # earlier attempt was interrupted, search by the stable topic marker;
            # never blindly create a second channel when the result is uncertain.
            marker = f"giveaway-winner:{gw['id']}:{winner_id}"
            reserved = await self.db.reserve_winner_job(int(gw['id']), winner_id)
            if not reserved:
                job = await self.db.fetchone("SELECT * FROM winner_ticket_jobs WHERE giveaway_id=? AND winner_id=?", (int(gw['id']), winner_id))
                if job and job['channel_id']:
                    return job['channel_id']
                key = (int(gw['id']), str(winner_id))
                now = asyncio.get_running_loop().time()
                if now < self._winner_reconciliation_retry.get(key, 0):
                    return None
                matches = await find_marked_channels(guild, marker)
                if len(matches) != 1:
                    self._winner_reconciliation_retry[key] = now + 120
                    if now >= self._winner_reconciliation_log.get(key, 0):
                        log.error("Winner job %s needs manual reconciliation; matching channels: %s", marker, len(matches))
                        self._winner_reconciliation_log[key] = now + 3600
                    return None
                self._winner_reconciliation_retry.pop(key, None)
                self._winner_reconciliation_log.pop(key, None)
                found = matches[0]
                await self.db.register_winner_channel(gw, winner_id, str(found.id), str(found.category_id) if found.category_id else None, job['claim_snapshot'] if job else None)
                return str(found.id)

            async with self._category_locks.setdefault(guild.id, asyncio.Lock()):
                cfg = await load_config(self.db, str(guild.id))
                category = None
                category_id = cfg['channels'].get('winner_ticket_category_id')
                if category_id:
                    cat = guild.get_channel(int(category_id))
                    if isinstance(cat, discord.CategoryChannel):
                        category = cat
                test_settings = await self.db.fetchone('SELECT category_id FROM test_ticket_settings WHERE guild_id=?',(str(guild.id),))
                if category and test_settings and str(category.id)==test_settings['category_id']:
                    log.error('Live winner tickets cannot use the isolated test category')
                    await self.db.execute("DELETE FROM winner_ticket_jobs WHERE giveaway_id=? AND winner_id=? AND state='creating' AND channel_id IS NULL", (int(gw['id']),winner_id))
                    return None
                if category and str(category.id) in {str(cfg['channels'].get('general_ticket_category_id')), str(cfg['channels'].get('staff_report_category_id'))}:
                    log.error('Giveaway winner category must be separate from support and report categories')
                    await self.db.execute("DELETE FROM winner_ticket_jobs WHERE giveaway_id=? AND winner_id=? AND state='creating' AND channel_id IS NULL", (int(gw['id']),winner_id))
                    return None
                if guild.me is None:
                    log.error('Cannot create winner ticket: bot member is unavailable')
                    await self.db.execute("DELETE FROM winner_ticket_jobs WHERE giveaway_id=? AND winner_id=? AND state='creating' AND channel_id IS NULL", (int(gw['id']),winner_id))
                    return None
                if category is None:
                    private = {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: discord.PermissionOverwrite(view_channel=True, manage_channels=True)}
                    staff_ids = cfg['roles']['staff_team_role_ids'] + cfg['roles']['high_staff_role_ids'] + [str(r.id) for r in manager_plus_roles(guild, cfg)]
                    for rid in set(staff_ids):
                        role = guild.get_role(int(rid))
                        if role:
                            private[role] = discord.PermissionOverwrite(view_channel=True)
                    category = await guild.create_category('Giveaway Winner Tickets', overwrites=private)
                    cfg['channels']['winner_ticket_category_id'] = str(category.id)
                    await save_config(self.db, str(guild.id), cfg)

            prize = gw["prize"] or "giveaway"
            winner = guild.get_member(int(winner_id))
            if winner is None:
                try:
                    winner = await guild.fetch_member(int(winner_id))
                except discord.HTTPException:
                    winner = None
            if winner is None and hasattr(self.bot,'fetch_user'):
                try: winner=await self.bot.fetch_user(int(winner_id))
                except discord.HTTPException: winner=None
            winner_name = winner.name if winner else f"user-{winner_id}"
            name = await unique_channel_name(guild, sanitize_channel_name(f"winner-{winner_name}", "winner"))

            # Snapshot the category; preserve category-specific role access while
            # retaining the existing auto-claim restrictions for ordinary staff.
            roles = cfg['roles']
            if not guild.chunked:
                await guild.chunk(cache=True)
            if not guild.chunked:
                raise ValueError('Cannot verify all server members for winner ticket permissions')
            # Take the permissions snapshot only after member loading yields,
            # so the claim calculation uses the same category state.
            overwrites = category_ticket_overwrites(guild, category)
            category_baseline=dump_category_snapshot(category_overwrite_snapshot(overwrites))
            high_ids = {str(r.id) for r in winner_high_roles(guild,cfg)}
            staff_ids = set(roles['staff_team_role_ids'] + roles['high_staff_role_ids'] + roles['ticket_manager_role_ids'] + roles['ticket_close_role_ids']) | high_ids
            snapshot = {}
            for role, overwrite in list(overwrites.items()):
                if (not isinstance(role, discord.Role) or role.id == guild.default_role.id
                        or str(role.id) in high_ids or not category.permissions_for(role).view_channel):
                    continue
                snapshot[str(role.id)] = {'view_channel':overwrite.view_channel,'send_messages':overwrite.send_messages,'read_message_history':overwrite.read_message_history,'changed_history':False}
                overwrite.send_messages = False
            for target, overwrite in list(overwrites.items()):
                if (isinstance(target, discord.Role) or target.id in (int(winner_id),int(gw['host_id']),guild.me.id)
                        or overwrite.send_messages is not True):
                    continue
                member = guild.get_member(target.id)
                member_roles = {str(role.id) for role in member.roles} if member is not None else set()
                if not (member_roles & high_ids):
                    snapshot[str(target.id)] = {'view_channel':overwrite.view_channel,'send_messages':overwrite.send_messages,'read_message_history':overwrite.read_message_history,'changed_history':False}
                    overwrite.send_messages = False
            for member in guild.members:
                if member.id in (int(winner_id),int(gw['host_id']),guild.me.id): continue
                member_roles = {str(role.id) for role in member.roles}
                old = next((key for key in overwrites if getattr(key, 'id', None) == member.id and not isinstance(key, discord.Role)), None)
                overwrite = overwrites.get(old, discord.PermissionOverwrite())
                # Explicit member allows beat role denies. Include them along
                # with ordinary configured staff to retain claim restrictions.
                needs_restriction = bool(member_roles & staff_ids) or overwrite.send_messages is True
                if needs_restriction and not (member_roles & high_ids) and category.permissions_for(member).view_channel:
                    snapshot.setdefault(str(member.id), {'view_channel':overwrite.view_channel,'send_messages':overwrite.send_messages,'read_message_history':overwrite.read_message_history,'changed_history':False})
                    grant_ticket_access(overwrites, member, send_messages=False)
            grant_ticket_access(overwrites, discord.Object(id=int(winner_id)), view_channel=True, send_messages=True,
                                add_reactions=True, embed_links=True, read_message_history=True)
            if int(gw['host_id']) != int(winner_id):
                grant_ticket_access(overwrites, discord.Object(id=int(gw['host_id'])), view_channel=True, send_messages=True)
            grant_ticket_access(overwrites, guild.me, view_channel=True, send_messages=True,
                                read_message_history=True, embed_links=True, attach_files=True)
            snapshot[str(gw['host_id'])] = {'view_channel':True,'send_messages':True,'read_message_history':None,'changed_history':False}
            if len(overwrites) > 100:
                raise ValueError('Cannot safely auto-claim: more than 100 permission overwrites are required')
            claim_snapshot = json.dumps(snapshot)
            await self.db.execute("UPDATE winner_ticket_jobs SET claim_snapshot=?,category_snapshot=?,category_snapshot_category_id=? WHERE giveaway_id=? AND winner_id=? AND state='creating'", (claim_snapshot,category_baseline,str(category.id),int(gw['id']),winner_id))

            request_started = True
            channel = await guild.create_text_channel(
                name=name, category=category, overwrites=overwrites, topic=marker,
                reason=f"Giveaway winner ticket for {winner_id}",
            )

            content, embed = self.winner_welcome(gw, winner_id)

            # Commit the external channel mapping and ticket in one local transaction.
            await self.db.register_winner_channel(gw, winner_id, str(channel.id), str(category.id), claim_snapshot)
            fresh = await self.db.get_giveaway_by_id(int(gw['id']))
            message = await channel.send(content=content, embed=embed, view=OpenTicketView(self.bot), allowed_mentions=winner_allowed_mentions([winner_id, gw['host_id']]))
            await self.db.set_winner_message_id(int(gw["id"]), winner_id, str(message.id))

            await self.bot.log_event(
                guild, "winner_ticket_created",
                f"Winner ticket created for <@{winner_id}> — giveaway #{gw['id']} ({prize}) in {channel.mention}",
                fields=[
                    ("Giveaway", f"#{gw['id']} — {prize}"),
                    ("Winner", f"<@{winner_id}>"),
                    ("Channel", f"{channel.name} ({channel.id})"),
                ], actor_id=str(gw['host_id']), activity_kind='giveaway',
            )
            await self.bot.storage.sync_database()
            return str(channel.id)
        except Exception as exc:  # noqa: BLE001
            if reserved and not request_started:
                await self.db.execute("DELETE FROM winner_ticket_jobs WHERE giveaway_id=? AND winner_id=? AND state='creating' AND channel_id IS NULL", (int(gw['id']),winner_id))
            log.exception("Winner ticket creation failed for %s: %s", winner_id, exc)
            return None

    @staticmethod
    def winner_welcome(gw, winner_id):
        prize = gw['prize'] or 'giveaway'
        content = f"<@{winner_id}> <@{gw['host_id']}>"
        embed = discord.Embed(title=f"🎁 Winner Ticket — {prize[:100]}",
            description=(f"Congratulations, you won **{prize}**!\n\n"
                f"**Giveaway host:** {gw['host_name'] or gw['host_id']}\n"
                f"**Giveaway ID:** #{gw['id']}\n"
                f"**Winners:** {gw['winner_count']}\n"
                + ("**Ticket claim:** Unclaimed; another authorised staff member must claim it.\n" if str(gw['host_id']) == str(winner_id) else f"**Automatically claimed by:** <@{gw['host_id']}>\n")), color=EMBED_BRAND_PURPLE)
        embed.add_field(name='🎉 How to claim your prize',value='Put your in-game name and proof of winning here (a screenshot or forward the winning message).',inline=False)
        embed.set_footer(text=f"Ticket ID: winner-{winner_id}-giveaway-{gw['id']}")
        return content, embed

    async def recover_winner_welcome(self, guild, gw, winner_id):
        """Repair missing welcome messages without duplicating a possibly sent message."""
        async with self._winner_locks.setdefault(int(gw['id']), asyncio.Lock()):
            fresh=await self.db.get_giveaway_by_id(int(gw['id']))
            info=json.loads(fresh['winner_tickets'] or '{}').get(str(winner_id)) if fresh else None
            if not info or info.get('message_id') or not info.get('channel_id'): return
            channel=guild.get_channel(int(info['channel_id']))
            if channel is None: return
            ticket=await self.db.fetchone("SELECT status,staff_id FROM tickets WHERE guild_id=? AND channel_id=?",(str(guild.id),str(channel.id)))
            if not ticket or ticket['status'] != 'open': return
            unclaimed_self_winner = str(gw['host_id']) == str(winner_id) and ticket['staff_id'] is None
            if not unclaimed_self_winner and str(ticket['staff_id']) != str(gw['host_id']): return
            content,embed=self.winner_welcome(gw,str(winner_id))
            # History access is mandatory: otherwise a sent-but-unrecorded message
            # could be duplicated after a crash or a Discord timeout.
            try:
                async for message in channel.history(limit=None):
                    if message.author.id == self.bot.user.id and any(e.footer.text == embed.footer.text for e in message.embeds):
                        if not message.components:
                            await message.edit(view=OpenTicketView(self.bot))
                        await self.db.set_winner_message_id(int(gw['id']),str(winner_id),str(message.id))
                        return
                sent=await channel.send(content=content,embed=embed,view=OpenTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
                await self.db.set_winner_message_id(int(gw['id']),str(winner_id),str(sent.id))
            except discord.HTTPException:
                log.exception('Could not recover winner welcome for giveaway %s; check channel history and send/embed permissions',gw['id'])

    async def ensure_winner_controls(self, guild, info):
        """Repair older bot-owned welcome messages without replacing custom controls."""
        if not info.get('channel_id') or not info.get('message_id'): return
        key=(int(info['channel_id']),int(info['message_id']))
        if key in self._winner_control_checked or self._winner_control_retry.get(key,0) > time.monotonic(): return
        # Failed fetches retry later; successes need only one check per process.
        self._winner_control_retry[key]=time.monotonic()+300
        channel=guild.get_channel(key[0])
        if channel is None: return
        ticket=await self.db.fetchone("SELECT status,ticket_type FROM tickets WHERE guild_id=? AND channel_id=?",(str(guild.id),str(key[0])))
        if not ticket or ticket['status']!='open' or ticket['ticket_type']!='winner':
            self._winner_control_checked.add(key)
            return
        try:
            message=await channel.fetch_message(key[1])
            if message.author.id != self.bot.user.id:
                self._winner_control_checked.add(key)
                return
            ids={getattr(item,'custom_id',None) for row in message.components for item in getattr(row,'children',())}
            if 'ticket:request-close' in ids:
                self._winner_control_checked.add(key)
                return
            if not ids <= {'ticket:claim','ticket:close','ticket:unclaim'}:
                log.warning('Winner welcome %s has custom controls; not replacing them',key[1])
                self._winner_control_checked.add(key)
                return
            await message.edit(view=OpenTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            self._winner_control_checked.add(key)
        except discord.HTTPException:
            log.warning('Could not update winner controls in channel %s; check history and edit permissions',key[0])

    async def _create_winner_tickets_for(self, guild: discord.Guild, gw: dict, winners: list[str], cfg: dict) -> list[str]:
        """Create one ticket per winner with safe retries (no duplicates)."""
        created = []
        for winner_id in winners:
            for attempt in range(3):
                channel_id = await self.create_winner_ticket(guild, gw, winner_id, cfg)
                if channel_id:
                    created.append(channel_id)
                    break
                await asyncio.sleep(2)
        return created

    # ------------------------------------------------------------------ #
    # Winner selection
    # ------------------------------------------------------------------ #
    async def _eligible_pool(self, guild_id: str, participants: list[str], exclude: list[str]) -> list[str]:
        pool = []
        for uid in participants:
            if uid in exclude:
                continue
            if await self._is_giveaway_blacklisted(guild_id, uid):
                continue
            pool.append(uid)
        return pool

    async def select_winners(self, guild_id: str, participants: list[str], winner_count: int, exclude: list[str]) -> list[str]:
        pool = list(dict.fromkeys(await self._eligible_pool(guild_id, participants, exclude)))
        random.SystemRandom().shuffle(pool)
        result = []
        for uid in pool:
            if not await self._is_giveaway_blacklisted(guild_id, uid):
                result.append(uid)
                if len(result) >= winner_count:
                    break
        return result

    # ------------------------------------------------------------------ #
    # Completing a giveaway
    # ------------------------------------------------------------------ #
    async def complete_giveaway(self, guild: discord.Guild, gw: dict, cfg: dict, *, due_only=False) -> tuple[list[str], str]:
        """Serialize completion so concurrent timer and manual requests cannot reroll."""
        lock = self._giveaway_locks.setdefault(int(gw["id"]), asyncio.Lock())
        async with lock:
            current = await self.db.get_giveaway_by_id(int(gw["id"]))
            if not current or current["status"] != "active":
                return (json.loads(current["winners"] or "[]") if current else []), "already completed"
            if due_only and (not current["ends_at_epoch"] or current["ends_at_epoch"]>now_epoch()): return [], "not yet due"
            return await self._complete_giveaway_locked(guild, dict(current), cfg)

    async def _complete_giveaway_locked(self, guild, gw, cfg):
        participants = json.loads(gw["participants"] or "[]")
        winner_count = int(gw["winner_count"])
        winners = await self.select_winners(
            str(guild.id), participants, winner_count, exclude=[]
        )

        ends_at = now_iso()
        await self.db.execute(
            "UPDATE giveaways SET winners = ?, status = 'completed', ends_at = ? WHERE id = ?",
            (json.dumps(winners), ends_at, int(gw["id"])),
        )
        gw["winners"] = winners
        gw["status"] = "completed"
        gw["ends_at"] = ends_at

        await self.announce_result(guild, gw, winners, cfg, reroll=False)

        # Create winner tickets (one per winner)
        if winners and cfg["giveaways"].get("auto_winner_tickets", True):
            await self._create_winner_tickets_for(guild, gw, winners, cfg)

        await self.bot.log_event(
            guild, "giveaway_completed",
            f"Giveaway **#{gw['id']}** ({gw['prize']}) completed. Winners: {', '.join(f'<@{w}>' for w in winners) or 'none'}.",
            fields=[("Giveaway", f"#{gw['id']} — {gw['prize']}"), ("Winners", ", ".join(f"<@{w}>" for w in winners) or "—")], actor_id=str(gw['host_id']), activity_kind='giveaway',
        )
        await self.bot.storage.sync_database()
        return winners, "completed"

    async def announce_result(self, guild, gw, winners, cfg, *, reroll=False):
        """Close the original entry post and send a new notification message."""
        channel = guild.get_channel(int(gw['channel_id'])) if gw.get('channel_id') else None
        if channel is None:
            log.error("Giveaway %s announcement channel is unavailable", gw['id'])
            return
        display = ', '.join(f'<@{uid}>' for uid in winners) or 'No eligible winners'
        if gw.get('message_id'):
            try:
                message = await channel.fetch_message(int(gw['message_id']))
                embed = discord.Embed(title='🎁 Giveaway Rerolled' if reroll else '🎁 Giveaway Ended',
                    description=f"**{gw['prize']}**\nWinners: {display}\nEntries are closed.", color=EMBED_BRAND_PURPLE)
                embed.add_field(name='Entries', value=str(len(json.loads(gw.get('participants') or '[]'))), inline=True)
                embed.set_footer(text=f"Giveaway ID: #{gw['id']}")
                await message.edit(content='This giveaway has ended.', embed=embed, view=None, allowed_mentions=discord.AllowedMentions.none())
                try:
                    await message.clear_reactions()
                except discord.HTTPException:
                    log.warning("Could not clear giveaway reactions for %s; check Manage Messages permission", gw['id'])
            except discord.HTTPException:
                log.exception("Could not update giveaway message %s", gw['id'])
        if winners:
            allowed = list(winners)
            if cfg['giveaways'].get('host_notify', True):
                allowed.append(gw['host_id'])
            host = f" Host: <@{gw['host_id']}>." if cfg['giveaways'].get('host_notify', True) else ''
            try:
                await channel.send(f"🎉 {'New winners' if reroll else 'Congratulations'} {display}! You won **{discord.utils.escape_mentions(gw['prize'])}**.{host}",
                    allowed_mentions=winner_allowed_mentions(allowed))
            except discord.HTTPException:
                log.exception("Could not send winner announcement for %s", gw['id'])

    async def apply_giveaway_edit(self,interaction,preview):
        guild=interaction.guild
        if not guild or guild.id!=preview.guild_id or not isinstance(interaction.user,discord.Member): return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.db,str(guild.id))
        if not self._can_manage(interaction.user,cfg,'creator'): return await interaction.response.send_message('Giveaway creator permission required.',ephemeral=True)
        table='scheduled_giveaways' if preview.scope=='scheduled' else 'giveaways'
        current=await self.db.fetchone(f'SELECT * FROM {table} WHERE guild_id=? AND id=?',(str(guild.id),preview.identifier))
        if not current: return await interaction.response.send_message('Giveaway not found.',ephemeral=True)
        if str(interaction.user.id)!=current['host_id'] and not is_manager_plus(interaction.user,cfg): return await interaction.response.send_message('Only the host or Manager+ can edit this giveaway.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        new_prize,new_duration,new_winners=preview.changes
        expected=preview.expected
        if preview.scope=='scheduled':
            changed=await self.db.execute_changed("UPDATE scheduled_giveaways SET prize=?,duration=?,winner_count=? WHERE id=? AND guild_id=? AND status='scheduled' AND prize=? AND duration=? AND winner_count=?",(new_prize,new_duration,new_winners,preview.identifier,str(guild.id),*expected[:3]))
            if not changed: return await interaction.followup.send('The schedule changed or started; open a new preview.',ephemeral=True)
        else:
            async with self._giveaway_locks.setdefault(preview.identifier,asyncio.Lock()):
                current=await self.db.fetchone('SELECT * FROM giveaways WHERE id=? AND guild_id=?',(preview.identifier,str(guild.id)))
                if not current or current['status']!='active' or (current['prize'],current['duration'],current['winner_count'],current['ends_at_epoch'])!=expected or current['ends_at_epoch']<=now_epoch():
                    return await interaction.followup.send('The giveaway changed, ended or expired; open a new preview.',ephemeral=True)
                channel=guild.get_channel(int(current['channel_id']))
                if channel is None or not current['message_id']: return await interaction.followup.send('The giveaway message is unavailable; no changes were made.',ephemeral=True)
                try:
                    message=await channel.fetch_message(int(current['message_id']))
                    if not message.embeds: return await interaction.followup.send('The giveaway embed is unavailable; no changes were made.',ephemeral=True)
                    old_embed=message.embeds[0].copy();embed=old_embed.copy()
                    ends=now_epoch()+new_duration if preview.reset_duration else current['ends_at_epoch']
                    embed.description=f"**Prize:** {new_prize}\n**Winners:** {new_winners}\n**Ends:** <t:{ends}:R> · <t:{ends}:F>"
                    await message.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    return await interaction.followup.send('Discord could not confirm the message edit; no database changes were made. Check the public message and retry if needed.',ephemeral=True)
                try:
                    changed=await self.db.execute_changed("UPDATE giveaways SET prize=?,duration=?,winner_count=?,ends_at=?,ends_at_epoch=? WHERE id=? AND guild_id=? AND status='active' AND prize=? AND duration=? AND winner_count=? AND ends_at_epoch=?",(new_prize,new_duration,new_winners,f'<t:{ends}:F>',ends,preview.identifier,str(guild.id),*expected))
                    if not changed: raise RuntimeError('Giveaway changed during edit')
                except Exception:
                    log.exception('Could not commit giveaway edit %s',preview.identifier)
                    try: await message.edit(embed=old_embed,allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException: return await interaction.followup.send('The update failed and the public message could not be restored. Ask an administrator to correct it immediately.',ephemeral=True)
                    return await interaction.followup.send('The update failed; the original message was restored.',ephemeral=True)
        await self.bot.log_event(guild,'giveaway_edited',f"{preview.scope.title()} giveaway #{preview.identifier} edited by <@{interaction.user.id}>.")
        await interaction.followup.send('Giveaway updated.',ephemeral=True)

    async def start_scheduled_giveaways(self):
        jobs=await self.db.fetchall("SELECT * FROM scheduled_giveaways WHERE status='scheduled' AND start_at<=? ORDER BY start_at,id LIMIT 25",(now_epoch(),))
        for row in jobs:
            if getattr(getattr(self.bot,'runtime',None),'emergency',False): break
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None: continue
            channel=guild.get_channel(int(row['channel_id']))
            host=guild.get_member(int(row['host_id']))
            if host is None:
                try: host=await guild.fetch_member(int(row['host_id']))
                except discord.NotFound:
                    await self.db.execute_changed("UPDATE scheduled_giveaways SET status='failed',error='Host left server' WHERE id=? AND status='scheduled'",(row['id'],));continue
                except discord.HTTPException: continue
            cfg=await load_config(self.db,str(guild.id))
            if not self._can_manage(host,cfg,'creator'):
                await self.db.execute_changed("UPDATE scheduled_giveaways SET status='failed',error='Host no longer authorised' WHERE id=? AND status='scheduled'",(row['id'],));continue
            if channel is None:
                await self.db.execute_changed("UPDATE scheduled_giveaways SET status='failed',error='Channel unavailable' WHERE id=? AND status='scheduled'",(row['id'],));continue
            # Reserve before the non-idempotent Discord send. A crash or
            # uncertain failure leaves 'posting' for manual review, never a duplicate.
            async with self.db._lock:
                db=self.db._conn
                try:
                    db.execute('BEGIN IMMEDIATE')
                    changed=db.execute("UPDATE scheduled_giveaways SET status='posting' WHERE id=? AND status='scheduled'",(row['id'],)).rowcount
                    if not changed: db.rollback();continue
                    row=db.execute('SELECT * FROM scheduled_giveaways WHERE id=?',(row['id'],)).fetchone()
                    ends=now_epoch()+row['duration']
                    cur=db.execute("""INSERT INTO giveaways(guild_id,prize,host_id,host_name,channel_id,duration,winner_count,participants,winners,previous_winners,status,ends_at,ends_at_epoch,winner_tickets,requirements,created_at,created_by) VALUES(?,?,?,?,?,?,?,'[]','[]','[]','starting',?,?,'{}',?,?,?)""",(row['guild_id'],row['prize'],row['host_id'],host.display_name,row['channel_id'],row['duration'],row['winner_count'],f'<t:{ends}:F>',ends,row['requirements'],now_iso(),row['host_id']))
                    gid=cur.lastrowid
                    db.execute('UPDATE scheduled_giveaways SET giveaway_id=? WHERE id=?',(gid,row['id']))
                    db.commit()
                except Exception: db.rollback();raise
            embed=discord.Embed(title='🎁 Giveaway',description=f"**Prize:** {row['prize']}\n**Winners:** {row['winner_count']}\n**Ends:** <t:{ends}:R> · <t:{ends}:F>",color=EMBED_BRAND_PURPLE)
            embed.add_field(name='Entries',value='0',inline=True)
            if row['requirements']: embed.add_field(name='📝 Requirements',value=row['requirements'][:1024],inline=False)
            embed.set_footer(text=f'Host: {host.display_name} · Giveaway ID: #{gid}')
            try:
                message=await channel.send(content=f'{host.mention} is hosting a giveaway! 🎉 Use the button below to enter.',embed=embed,view=GiveawayEntryView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception('Scheduled giveaway %s may not have posted; manual review required',row['id'])
                await self.db.execute("UPDATE scheduled_giveaways SET error='Posting uncertain; inspect channel before retrying' WHERE id=?",(row['id'],))
                continue
            async with self.db._lock:
                db=self.db._conn
                try:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute("UPDATE giveaways SET status='active',message_id=? WHERE id=? AND status='starting'",(str(message.id),gid))
                    db.execute("UPDATE scheduled_giveaways SET status='started',error=NULL WHERE id=? AND status='posting'",(row['id'],))
                    db.commit()
                except Exception: db.rollback();raise
            await self.bot.log_event(guild,'giveaway_created',f"Scheduled giveaway #{gid} started in <#{row['channel_id']}>.",fields=[('Giveaway',f"#{gid} — {row['prize']}")],actor_id=str(host.id),activity_kind='giveaway')
            await self.bot.storage.sync_database()

    async def check_active_giveaways(self) -> None:
        rows = await self.db.fetchall(
            "SELECT * FROM giveaways WHERE status = 'active' AND ends_at_epoch IS NOT NULL AND ends_at_epoch <= ?",
            (now_epoch(),),
        )
        for row in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            gw = dict(row)
            guild = self.bot.get_guild(int(gw["guild_id"]))
            if guild is None:
                continue
            try:
                cfg = await load_config(self.db, str(guild.id))
                log.info("Processing expired giveaway #%s in %s", gw["id"], guild.name)
                await self.complete_giveaway(guild, gw, cfg, due_only=True)
            except Exception as exc:  # noqa: BLE001
                log.error("Failed to complete giveaway #%s: %s", gw["id"], exc)

    async def recover_completed_winner_tickets(self):
        """Reconcile completed jobs after restart; uncertain results stay manual."""
        rows = await self.db.fetchall("SELECT * FROM giveaways WHERE status = 'completed'")
        control_budget=25  # Avoid a startup burst of Discord message fetches.
        for row in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            gw = dict(row)
            guild = self.bot.get_guild(int(gw['guild_id']))
            if guild is None:
                continue
            cfg = await load_config(self.db, str(guild.id))
            current = json.loads(gw['winner_tickets'] or '{}')
            if cfg['giveaways'].get('auto_winner_tickets', True):
                expected = set(json.loads(gw['winners'] or '[]')) | set(json.loads(gw['previous_winners'] or '[]'))
                for winner_id in sorted(expected - set(current)):
                    await self.create_winner_ticket(guild, gw, str(winner_id), cfg)
            for winner_id, info in current.items():
                if not info.get('message_id'):
                    await self.recover_winner_welcome(guild, gw, str(winner_id))
                elif control_budget and info.get('channel_id'):
                    key=(int(info['channel_id']),int(info['message_id']))
                    if key not in self._winner_control_checked and self._winner_control_retry.get(key,0) <= time.monotonic():
                        await self.ensure_winner_controls(guild, info)
                        control_budget-=1

    # ------------------------------------------------------------------ #
    # Reactions → participants
    # ------------------------------------------------------------------ #
    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if (getattr(getattr(self.bot, 'runtime', None), 'maintenance', False) or getattr(getattr(self.bot, 'runtime', None), 'emergency', False)) and not is_operator(discord.Object(id=payload.user_id)): return
        if payload.user_id == self.bot.user.id:
            return
        if payload.message_id is None or str(payload.emoji) != ENTRY_EMOJI:
            return
        gw = await self.db.get_giveaway_by_message(payload.message_id)
        if gw is None or gw["status"] != "active":
            return
        user_id = str(payload.user_id)
        if await self._is_giveaway_blacklisted(str(payload.guild_id), user_id):
            # Rejected — remove the reaction
            try:
                channel = self.bot.get_channel(payload.channel_id) or await self.bot.fetch_channel(payload.channel_id)
                message = await channel.fetch_message(payload.message_id)
                await message.remove_reaction(payload.emoji, discord.Object(id=payload.user_id))
            except (discord.HTTPException, discord.Forbidden):
                pass
            try:
                target = payload.member or self.bot.get_user(payload.user_id) or await self.bot.fetch_user(payload.user_id)
                await target.send('You are blacklisted from this action.')
            except discord.HTTPException:
                log.info('Could not DM giveaway blacklist denial to %s', user_id)
            guild = self.bot.get_guild(payload.guild_id)
            if guild is not None:
                await self.bot.log_event(
                    guild,
                    "blacklist_added",
                    f"Blacklisted user {user_id} attempted to enter giveaway #{gw['id']}; reaction removed.",
                )
            return
        if payload.guild_id is None or str(gw["guild_id"]) != str(payload.guild_id):
            return
        if payload.member is not None and payload.member.bot:
            return
        async with self._giveaway_locks.setdefault(int(gw['id']), asyncio.Lock()):
            changed = await self.db.update_participant(int(gw["id"]), user_id, True)
        if changed:
            await self.refresh_entry_count(int(gw['id']))

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if (getattr(getattr(self.bot, 'runtime', None), 'maintenance', False) or getattr(getattr(self.bot, 'runtime', None), 'emergency', False)) and not is_operator(discord.Object(id=payload.user_id)): return
        if str(payload.emoji) != ENTRY_EMOJI or payload.message_id is None:
            return
        gw = await self.db.get_giveaway_by_message(payload.message_id)
        if gw is None:
            return
        if payload.guild_id is None or str(gw["guild_id"]) != str(payload.guild_id):
            return
        async with self._giveaway_locks.setdefault(int(gw['id']), asyncio.Lock()):
            changed = await self.db.update_participant(int(gw["id"]), str(payload.user_id), False)
        if changed:
            await self.refresh_entry_count(int(gw['id']))

    # ------------------------------------------------------------------ #
    # Giveaway lookup
    # ------------------------------------------------------------------ #
    async def _find_giveaway(self, target: str) -> Optional[dict]:
        """target: numeric id or a message link containing the message id."""
        if target is None:
            return None
        text = str(target).strip()
        # message link https://discord.com/channels/guild/channel/message
        if "/channels/" in text:
            msg_id = text.rstrip("/").split("/")[-1]
            row = await self.db.get_giveaway_by_message(msg_id)
            return dict(row) if row else None
        try:
            row = await self.db.get_giveaway_by_id(int(text))
            return dict(row) if row else None
        except ValueError:
            return None

    # ------------------------------------------------------------------ #
    # Slash commands
    # ------------------------------------------------------------------ #
    async def create_giveaway(self, interaction: discord.Interaction, prize: str, duration: Optional[str] = None,
                              winners: Optional[int] = None, channel: Optional[discord.TextChannel] = None,
                              requirements: Optional[str] = None, *, confirmed: bool = False, start_after: Optional[str] = None):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("Not in a guild.", ephemeral=True)
        cfg = await load_config(self.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member) or not self._can_manage(user, cfg, "creator"):
            return await interaction.response.send_message(
                "❌ You do not have permission to create giveaways. "
                "Only users with a configured Giveaway Creator role can do this.",
                ephemeral=True,
            )
        if not prize.strip() or len(prize) > 256:
            return await interaction.response.send_message("Prize must be 1–256 characters.", ephemeral=True)

        announcement = channel or interaction.channel
        if not isinstance(announcement, discord.TextChannel):
            return await interaction.response.send_message(
                "Use this command in a server text channel or choose a text channel.", ephemeral=True
            )

        try:
            dur = parse_duration(duration) if duration is not None else int(cfg["giveaways"].get("default_duration_seconds", 86400))
            if dur < 60 or dur > 365 * 86400:
                raise ValueError('Duration must be between 1 minute and 365 days.')
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        try:
            delay=parse_duration(start_after) if start_after else 0
        except ValueError as exc:
            return await interaction.response.send_message('Start delay: '+str(exc),ephemeral=True)
        wc = int(winners) if winners is not None else int(cfg["giveaways"].get("default_winner_count", 1))
        if wc < 1 or wc > 100:
            return await interaction.response.send_message(
                "Number of winners must be between 1 and 100.", ephemeral=True
            )
        host = user
        if not confirmed:
            preview = discord.Embed(title='Giveaway preview', description=f'**Prize:** {discord.utils.escape_mentions(prize)}\n**Duration:** {fmt_duration(dur)}\n**Winners:** {wc}\n**Channel:** {announcement.mention}\n**Host:** {host.mention}', color=EMBED_BRAND_PURPLE)
            if delay: preview.add_field(name='Scheduled start',value=f'{fmt_duration(delay)} after confirmation',inline=False)
            if requirements:
                preview.add_field(name='Requirements', value=requirements[:1024], inline=False)
            preview.set_footer(text='Confirm within 5 minutes. The giveaway duration starts when posted.')
            return await interaction.response.send_message(embed=preview, view=GiveawayPreview(self, user.id, prize, f'{dur}s', wc, announcement, requirements, f'{delay}s' if delay else None), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        if delay:
            start_at=now_epoch()+delay
            job=await self.db.execute("INSERT INTO scheduled_giveaways(guild_id,host_id,channel_id,prize,duration,winner_count,requirements,start_at,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",(str(guild.id),str(user.id),str(announcement.id),prize,dur,wc,requirements,start_at,'scheduled',now_iso()))
            await interaction.response.send_message(f'Giveaway scheduled as job #{job} in {announcement.mention}; starts <t:{start_at}:R>. Use /gw scheduled to review or cancel it.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            await self.bot.log_event(guild,'giveaway_scheduled',f'Giveaway schedule #{job} created by <@{user.id}>, starts <t:{start_at}:F>.')
            return
        ends_at = now_epoch() + dur

        content = f"{host.mention} is hosting a giveaway! 🎉 Use the button below to enter."
        embed = discord.Embed(
            title="🎁 Giveaway",
            description=f"**Prize:** {prize}\n**Winners:** {wc}\n**Ends:** <t:{ends_at}:R> · <t:{ends_at}:F>",
            color=EMBED_BRAND_PURPLE,
        )
        embed.add_field(name='Entries', value='0', inline=True)
        if requirements:
            embed.add_field(name="📝 Requirements", value=requirements[:1024], inline=False)
        embed.set_footer(text=f"Host: {host.display_name} · Giveaway ID pending")

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await announcement.send(content=content, embed=embed, view=GiveawayEntryView(self.bot))
        except discord.HTTPException as exc:
            return await interaction.followup.send(
                f"❌ Could not post the giveaway: {exc}", ephemeral=True
            )

        gw_id = await self.db.execute(
            """INSERT INTO giveaways
                (guild_id, prize, host_id, host_name, message_id, channel_id, duration,
                 winner_count, participants, winners, previous_winners, status,
                 ends_at, ends_at_epoch, winner_tickets, requirements, created_at, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', '[]', '[]', 'active', ?, ?, '{}', ?, ?, ?)""",
            (
                str(guild.id), prize, str(host.id), host.display_name,
                str(message.id), str(announcement.id), dur, wc,
                f"<t:{ends_at}:F>", ends_at, requirements, now_iso(), str(user.id),
            ),
        )
        embed.set_footer(text=f"Host: {host.display_name} · Giveaway ID: #{gw_id}")
        try:
            await message.edit(embed=embed)
        except discord.HTTPException:
            log.exception("Could not update giveaway post with ID %s", gw_id)

        await self.bot.log_event(
            guild, "giveaway_created",
            f"Giveaway **#{gw_id}** ({prize}) created by {user.mention} in {announcement.mention}. "
            f"Host: {host.mention}, duration: {fmt_duration(dur)}, winners: {wc}.",
            fields=[("Giveaway", f"#{gw_id} — {prize}")], actor_id=str(host.id), activity_kind='giveaway',
        )
        await self.bot.storage.sync_database()
        await interaction.followup.send(
            f"🎁 Giveaway **#{gw_id}** created in {announcement.mention}.",
            ephemeral=True,
        )



class GiveawayBlacklist(app_commands.Group):
    @app_commands.command(name="view", description="View blacklisted users and roles")
    async def bl_view(self, interaction: discord.Interaction):
        await view_blacklist(self.cog, interaction, "giveaway")

    @app_commands.command(name="add-role", description="Blacklist a role")
    async def bl_add_role(self, interaction: discord.Interaction, role: discord.Role, reason: Optional[str] = None):
        await update_role(self.cog, interaction, role, reason, "giveaway", True)

    @app_commands.command(name="remove-role", description="Remove a role from the blacklist")
    async def bl_remove_role(self, interaction: discord.Interaction, role: discord.Role):
        await update_role(self.cog, interaction, role, None, "giveaway", False)

    @app_commands.command(name="add", description="Blacklist a user from giveaways")
    @app_commands.describe(user="The user to blacklist", reason="Reason (optional)")
    async def bl_add(self, interaction: discord.Interaction, user: Optional[discord.User] = None, reason: Optional[str] = None, role: Optional[discord.Role] = None):
        if (user is None) == (role is None):
            return await interaction.response.send_message("Choose either a user or a role.", ephemeral=True)
        if role is not None:
            return await update_role(self.cog, interaction, role, reason, "giveaway", True)
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage(user_member, cfg, "blacklist_manager"):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage the giveaway blacklist.", ephemeral=True
            )
        if cfg["blacklists"].get("reason_mandatory", True) and not reason:
            return await interaction.response.send_message(
                "⚠️ A reason is mandatory for this blacklist.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.db.execute(
            """INSERT INTO giveaway_blacklist (guild_id, user_id, reason, staff_id, added_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                   reason = excluded.reason, staff_id = excluded.staff_id, added_at = excluded.added_at""",
            (
                str(interaction.guild.id), str(user.id), reason,
                str(interaction.user.id), now_iso(),
            ),
        )
        dm_delivered = await notify_user(user, interaction.guild, "giveaway", reason)
        if cfg["blacklists"].get("log_actions", True):
            await self.cog.bot.log_event(
                interaction.guild, "blacklist_added",
                f"User {user.mention} ({user.id}) blacklisted from GIVEAWAYS by {interaction.user.mention}. "
                f"Reason: {reason or '—'}. DM: {'delivered' if dm_delivered else 'failed'}",
                channel_id=cfg["blacklists"].get("log_channel_id"),
            )
        await self.cog.bot.storage.sync_database()
        await interaction.followup.send(
            f"🚫 {user.mention} added to the giveaway blacklist. " + ("DM delivered." if dm_delivered else "DM failed; they may have DMs closed."), ephemeral=True
        )

    @app_commands.command(name="remove", description="Remove a user from the giveaway blacklist")
    @app_commands.describe(user="The user to un-blacklist")
    async def bl_remove(self, interaction: discord.Interaction, user: Optional[discord.User] = None, role: Optional[discord.Role] = None):
        if (user is None) == (role is None):
            return await interaction.response.send_message("Choose either a user or a role.", ephemeral=True)
        if role is not None:
            return await update_role(self.cog, interaction, role, None, "giveaway", False)
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage(user_member, cfg, "blacklist_manager"):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage the giveaway blacklist.", ephemeral=True
            )
        row = await self.cog.db.fetchone(
            "SELECT 1 FROM giveaway_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(interaction.guild.id), str(user.id)),
        )
        if not row:
            return await interaction.response.send_message(
                "That user is not on the giveaway blacklist.", ephemeral=True
            )
        await self.cog.db.execute(
            "DELETE FROM giveaway_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(interaction.guild.id), str(user.id)),
        )
        if cfg["blacklists"].get("log_actions", True):
            await self.cog.bot.log_event(
                interaction.guild, "blacklist_removed",
                f"User {user.mention} ({user.id}) removed from the GIVEAWAY blacklist by {interaction.user.mention}.",
                channel_id=cfg["blacklists"].get("log_channel_id"),
            )
        await self.cog.bot.storage.sync_database()
        await interaction.response.send_message(
            f"✅ Removed {user.mention} from the giveaway blacklist.", ephemeral=True
        )

    @app_commands.command(name="list", description="List giveaway-blacklisted users")
    async def bl_list(self, interaction: discord.Interaction):
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage(user_member, cfg, "blacklist_manager"):
            return await interaction.response.send_message(
                "❌ You do not have permission to view the giveaway blacklist.", ephemeral=True
            )
        rows = await self.cog.db.fetchall(
            "SELECT * FROM giveaway_blacklist WHERE guild_id = ? ORDER BY added_at DESC",
            (str(interaction.guild.id),),
        )
        if not rows:
            return await interaction.response.send_message(
                "The giveaway blacklist is empty.", ephemeral=True
            )
        embeds = []
        for i in range(0, len(rows), 10):
            chunk = rows[i : i + 10]
            embeds.append(
                discord.Embed(
                    title=f"Giveaway Blacklist ({len(rows)} entries)",
                    description="\n".join(
                        f"• <@{r['user_id']}> — {r['reason'] or 'no reason'} (added {r['added_at']})"
                        for r in chunk
                    ),
                    color=0xe74c3c,
                )
            )
        await interaction.response.send_message(embeds=embeds, ephemeral=True)

    @app_commands.command(name="check", description="Check a user's giveaway blacklist status")
    @app_commands.describe(user="The user to check")
    async def bl_check(self, interaction: discord.Interaction, user: discord.User):
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage(user_member, cfg, "blacklist_manager"):
            return await interaction.response.send_message(
                "❌ You do not have permission to check the giveaway blacklist.", ephemeral=True
            )
        row = await self.cog.db.fetchone(
            "SELECT * FROM giveaway_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(interaction.guild.id), str(user.id)),
        )
        member = interaction.guild.get_member(user.id)
        if not row and member is None:
            try:
                member = await interaction.guild.fetch_member(user.id)
            except discord.HTTPException:
                return await interaction.response.send_message("Cannot verify this user's roles in the server.", ephemeral=True)
        if not row and await blocked_by_role(self.cog.db, str(interaction.guild.id), 'giveaway', member):
            return await interaction.response.send_message(f"{user.mention} is blocked by a blacklisted role.", ephemeral=True)
        if row:
            embed = discord.Embed(
                title="🚫 Giveaway Blacklisted",
                description=f"{user.mention} is **blacklisted** from giveaways.",
                color=0xe74c3c,
            )
            embed.add_field(name="Reason", value=row["reason"] or "—", inline=False)
            embed.add_field(name="Added by", value=row["staff_id"], inline=False)
            embed.add_field(name="Added at", value=row["added_at"], inline=False)
        else:
            embed = discord.Embed(
                title="✅ Not Giveaway Blacklisted",
                description=f"{user.mention} can enter giveaways.",
                color=0x2ecc71,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class GiveawayGroup(app_commands.Group):
    blacklist = GiveawayBlacklist(name="blacklist", description="Manage the giveaway blacklist")
    def __init__(self, **kwargs):
        cog = kwargs.pop("cog", None)
        super().__init__(**kwargs)
        self.cog = cog
        for child in self._children.values():
            if isinstance(child, app_commands.Group):
                child.cog = cog

    @app_commands.command(name="create", description="Create a giveaway in this channel")
    @app_commands.describe(prize="Prize", duration="Duration, e.g. 6m, 2h, 1d; numbers alone mean minutes", winners="Number of winners", start_after="Delay before posting, e.g. 2h or 1d")
    async def create(self, interaction: discord.Interaction, prize: str, duration: Optional[str] = None,
                     winners: Optional[int] = None, channel: Optional[discord.TextChannel] = None,
                     requirements: Optional[str] = None, start_after: Optional[str] = None):
        await self.cog.create_giveaway(interaction, prize, duration, winners, channel, requirements, start_after=start_after)

    @app_commands.command(name='edit',description='Edit a scheduled or active giveaway')
    @app_commands.choices(scope=[app_commands.Choice(name='Scheduled job',value='scheduled'),app_commands.Choice(name='Active giveaway',value='active')])
    @app_commands.describe(identifier='Schedule job ID or active giveaway ID',prize='New prize',duration='New duration, e.g. 2h or 1d',winners='New winner count')
    async def edit(self,interaction:discord.Interaction,scope:app_commands.Choice[str],identifier:int,prize:Optional[str]=None,duration:Optional[str]=None,winners:Optional[int]=None):
        guild=interaction.guild
        if not guild or not isinstance(interaction.user,discord.Member): return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(guild.id))
        if not self.cog._can_manage(interaction.user,cfg,'creator'): return await interaction.response.send_message('Giveaway creator permission required.',ephemeral=True)
        if scope.value not in ('scheduled','active'): return await interaction.response.send_message('Invalid giveaway type.',ephemeral=True)
        table='scheduled_giveaways' if scope.value=='scheduled' else 'giveaways'
        row=await self.cog.db.fetchone(f'SELECT * FROM {table} WHERE guild_id=? AND id=?',(str(guild.id),identifier))
        if not row or row['status']!=('scheduled' if scope.value=='scheduled' else 'active'): return await interaction.response.send_message('No editable giveaway found for that ID and type.',ephemeral=True)
        if str(interaction.user.id)!=row['host_id'] and not is_manager_plus(interaction.user,cfg): return await interaction.response.send_message('Only the host or Manager+ can edit this giveaway.',ephemeral=True)
        if prize is None and duration is None and winners is None: return await interaction.response.send_message('Specify a prize, duration or winner count to change.',ephemeral=True)
        if prize is not None and (not prize.strip() or len(prize)>256): return await interaction.response.send_message('Prize must be 1–256 characters.',ephemeral=True)
        try: new_duration=parse_duration(duration) if duration is not None else row['duration']
        except ValueError as exc: return await interaction.response.send_message(str(exc),ephemeral=True)
        if winners is not None and not 1<=winners<=100: return await interaction.response.send_message('Number of winners must be between 1 and 100.',ephemeral=True)
        new_prize=prize.strip() if prize is not None else row['prize'];new_winners=winners if winners is not None else row['winner_count']
        expected=(row['prize'],row['duration'],row['winner_count']) + ((row['ends_at_epoch'],) if scope.value=='active' else ())
        if scope.value=='active' and (not row['ends_at_epoch'] or row['ends_at_epoch']<=now_epoch()): return await interaction.response.send_message('This giveaway has expired and cannot be edited.',ephemeral=True)
        view=GiveawayEditPreview(self.cog,interaction.user.id,guild.id,scope.value,identifier,expected,(new_prize,new_duration,new_winners));view.reset_duration=duration is not None
        note='Duration sets the time remaining from confirmation.' if scope.value=='active' and duration is not None else ('The scheduled start time does not change.' if scope.value=='scheduled' else 'The current end time will not change.')
        embed=discord.Embed(title='Confirm giveaway edit',description=f"**Prize:** {discord.utils.escape_mentions(new_prize)}\n**Duration:** {fmt_duration(new_duration)}\n**Winners:** {new_winners}\n\n{note}",color=discord.Color.orange())
        await interaction.response.send_message(embed=embed,view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='active',description='List current giveaways in this server')
    async def active(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message('This command is only available inside a server.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        rows = await self.cog.db.fetchall(
            "SELECT id,prize,host_id,channel_id,message_id,winner_count,ends_at_epoch "
            "FROM giveaways WHERE guild_id=? AND status='active' "
            "AND (ends_at_epoch IS NULL OR ends_at_epoch>?) "
            "ORDER BY COALESCE(ends_at_epoch,9223372036854775807),id DESC LIMIT 21",
            (str(guild.id), now_epoch()),
        )
        lines = []
        for row in rows[:20]:
            prize = discord.utils.escape_mentions(" ".join(str(row['prize'] or 'Untitled').split()))[:120]
            channel_id = str(row['channel_id'] or '')
            message_id = str(row['message_id'] or '')
            if (channel_id.isascii() and channel_id.isdigit() and 1 <= len(channel_id) <= 24
                    and message_id.isascii() and message_id.isdigit() and 1 <= len(message_id) <= 24):
                location = f"[open giveaway](https://discord.com/channels/{guild.id}/{channel_id}/{message_id})"
            elif channel_id.isascii() and channel_id.isdigit() and 1 <= len(channel_id) <= 24:
                location = f"<#{channel_id}>"
            else:
                location = "channel unavailable"
            ending = row['ends_at_epoch']
            ends = f" · ends <t:{int(ending)}:R>" if isinstance(ending, int) and ending > 0 else ""
            host_id = str(row['host_id'] or '')
            host = f" · host <@{host_id}>" if host_id.isascii() and host_id.isdigit() and 1 <= len(host_id) <= 24 else ""
            lines.append(f"**#{row['id']}** · {prize} · {row['winner_count']} winner(s){ends}{host} · {location}")
        description = "\n".join(lines) or "No active giveaways were found."
        if len(description) > 3900:
            description = description[:3890].rstrip() + "…"
        embed = discord.Embed(title="Active giveaways", description=description, color=discord.Color.blurple())
        if len(rows) > 20:
            embed.set_footer(text="Showing the 20 giveaways ending soonest.")
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='history',description='Privately list recent completed giveaways (creator permission)')
    async def history(self,interaction:discord.Interaction,host:Optional[discord.Member]=None):
        guild=interaction.guild
        if not guild or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('Server members only.',ephemeral=True)
        if host and host.guild.id!=guild.id:
            return await interaction.response.send_message('Choose a host from this server.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(guild.id))
        if not self.cog._can_manage(interaction.user,cfg,'creator'):
            return await interaction.response.send_message('Giveaway creator permission required.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        query=("SELECT id,prize,host_id,channel_id,message_id,ends_at,created_at FROM giveaways "
               "WHERE guild_id=? AND status='completed'")
        params=[str(guild.id)]
        if host is not None:
            query+=' AND host_id=?';params.append(str(host.id))
        rows=await self.cog.db.fetchall(query+" ORDER BY COALESCE(NULLIF(ends_at,''),created_at) DESC,id DESC LIMIT 21",tuple(params))
        lines=[]
        for row in rows[:20]:
            prize=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['prize'] or 'Untitled').split())))[:100]
            host_id=str(row['host_id'] or '')
            host_text=f'`{host_id}`' if host_id.isascii() and host_id.isdigit() and 1<=len(host_id)<=24 else 'unknown host'
            channel_id=str(row['channel_id'] or '')
            message_id=str(row['message_id'] or '')
            if (channel_id.isascii() and channel_id.isdigit() and 1<=len(channel_id)<=24
                    and message_id.isascii() and message_id.isdigit() and 1<=len(message_id)<=24):
                location=f'[open post](https://discord.com/channels/{guild.id}/{channel_id}/{message_id})'
            elif channel_id.isascii() and channel_id.isdigit() and 1<=len(channel_id)<=24:
                location=f'<#{channel_id}>'
            else:
                location='channel unavailable'
            completed=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['ends_at'] or row['created_at'] or 'unknown').replace('`','').split())))[:40]
            lines.append(f"**#{row['id']}** · {prize} · host {host_text} · completed {completed} · {location}")
        description='\n'.join(lines) or 'No completed giveaways were found.'
        if len(description)>3900:
            description=description[:3890]
            if '\n' in description:description=description.rsplit('\n',1)[0]
            description=description.rstrip()+'…'
        embed=discord.Embed(title='Recent completed giveaways',description=description,color=discord.Color.blurple())
        if len(rows)>20:
            embed.set_footer(text='Showing the 20 most recently completed records; winners and entrant data are intentionally omitted.')
        else:
            embed.set_footer(text=f'{len(rows)} completed giveaway(s); winners and entrant data are intentionally omitted.')
        await interaction.followup.send(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='scheduled',description='List or cancel scheduled giveaways')
    @app_commands.describe(cancel_id='Optional schedule job ID to cancel')
    async def scheduled(self,interaction:discord.Interaction,cancel_id:Optional[int]=None):
        if not interaction.guild or not isinstance(interaction.user,discord.Member): return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(interaction.guild.id))
        if not self.cog._can_manage(interaction.user,cfg,'creator'): return await interaction.response.send_message('Giveaway creator permission required.',ephemeral=True)
        gid=str(interaction.guild.id)
        if cancel_id is not None:
            job=await self.cog.db.fetchone('SELECT * FROM scheduled_giveaways WHERE id=? AND guild_id=?',(cancel_id,gid))
            if not job: return await interaction.response.send_message('Schedule not found.',ephemeral=True)
            if str(interaction.user.id)!=job['host_id'] and not is_manager_plus(interaction.user,cfg): return await interaction.response.send_message('Only the host or Manager+ can cancel this schedule.',ephemeral=True)
            changed=await self.cog.db.execute_changed("UPDATE scheduled_giveaways SET status='cancelled' WHERE id=? AND guild_id=? AND status='scheduled'",(cancel_id,gid))
            if not changed: return await interaction.response.send_message('This schedule has already started, is posting, or was cancelled.',ephemeral=True)
            await self.cog.bot.log_event(interaction.guild,'giveaway_schedule_cancelled',f'Schedule #{cancel_id} cancelled by <@{interaction.user.id}>.')
            return await interaction.response.send_message('Scheduled giveaway cancelled.',ephemeral=True)
        rows=await self.cog.db.fetchall("SELECT * FROM scheduled_giveaways WHERE guild_id=? AND status IN ('scheduled','posting','failed') ORDER BY start_at LIMIT 20",(gid,))
        lines=[f"#{r['id']} · {discord.utils.escape_mentions(r['prize'])[:100]} · <t:{r['start_at']}:R> · {r['status']}" + (' (check channel before retrying)' if r['status']=='posting' else '') for r in rows]
        await interaction.response.send_message(embed=discord.Embed(title='Scheduled giveaways',description='\n'.join(lines) or 'No pending schedules.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-schedule',description='Resolve an uncertain scheduled giveaway post (Manager+)')
    @app_commands.describe(job_id='Schedule ID stuck posting',message_id='Bot giveaway message ID; omit only after confirming no post exists')
    async def resolve_schedule(self,interaction:discord.Interaction,job_id:int,message_id:Optional[str]=None):
        if not interaction.guild or not isinstance(interaction.user,discord.Member): return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg): return await interaction.response.send_message('Manager+ only.',ephemeral=True)
        job=await self.cog.db.fetchone("SELECT * FROM scheduled_giveaways WHERE id=? AND guild_id=? AND status='posting'",(job_id,str(interaction.guild.id)))
        if not job or not job['giveaway_id']: return await interaction.response.send_message('No uncertain schedule found.',ephemeral=True)
        if message_id is not None:
            if not message_id.isdigit(): return await interaction.response.send_message('Provide a numeric message ID.',ephemeral=True)
            channel=interaction.guild.get_channel(int(job['channel_id']))
            if channel is None: return await interaction.response.send_message('The scheduled channel is unavailable.',ephemeral=True)
            await interaction.response.defer(ephemeral=True,thinking=True)
            try: msg=await channel.fetch_message(int(message_id))
            except discord.HTTPException: return await interaction.followup.send('Could not fetch that message from the scheduled channel.',ephemeral=True)
            expected=f"Giveaway ID: #{job['giveaway_id']}"
            if msg.author.id!=self.cog.bot.user.id or not msg.embeds or expected not in (msg.embeds[0].footer.text or ''):
                return await interaction.followup.send('That is not the matching bot-authored giveaway message.',ephemeral=True)
        else:
            await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.cog.db._lock:
            db=self.cog.db._conn
            try:
                db.execute('BEGIN IMMEDIATE')
                changed=db.execute("UPDATE scheduled_giveaways SET status=?,error=NULL WHERE id=? AND status='posting'",('started' if message_id else 'abandoned',job_id)).rowcount
                if not changed: db.rollback();return await interaction.followup.send('Schedule was already resolved.',ephemeral=True)
                db.execute("UPDATE giveaways SET status=?,message_id=? WHERE id=? AND status='starting'",('active' if message_id else 'abandoned',message_id,job['giveaway_id']))
                db.commit()
            except Exception: db.rollback();raise
        await self.cog.bot.log_event(interaction.guild,'giveaway_schedule_resolved',f"Schedule #{job_id} resolved by <@{interaction.user.id}>: {'recovered' if message_id else 'abandoned'}.")
        await interaction.followup.send('Schedule recovered.' if message_id else 'Schedule abandoned. Create a new giveaway if needed.',ephemeral=True)

    @app_commands.command(name="reroll", description="Reroll the winners of a completed giveaway")
    @app_commands.describe(giveaway="Giveaway ID or message link")
    async def gw_reroll(self, interaction: discord.Interaction, giveaway: str):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("Not in a guild.", ephemeral=True)
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member) or not self.cog._can_manage(user, cfg, "reroll"):
            return await interaction.response.send_message(
                "❌ You do not have permission to reroll giveaways.", ephemeral=True
            )
        gw = await self.cog._find_giveaway(giveaway)
        if gw is None or str(gw["guild_id"]) != str(guild.id):
            return await interaction.response.send_message(
                "Giveaway not found.", ephemeral=True
            )
        if gw["status"] != "completed":
            return await interaction.response.send_message(
                "That giveaway is still active.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True, thinking=True)
        participants = json.loads(gw["participants"] or "[]")
        old_winners = json.loads(gw["winners"] or "[]")
        previous = list(dict.fromkeys(json.loads(gw["previous_winners"] or "[]") + old_winners))
        new_winners = await self.cog.select_winners(
            str(guild.id), participants, int(gw["winner_count"]), exclude=previous
        )
        if not new_winners:
            return await interaction.followup.send(
                "❌ No eligible participants left (everyone is blacklisted or has already won).",
                ephemeral=True,
            )

        await self.cog.db.execute(
            "UPDATE giveaways SET winners = ?, previous_winners = ?, status = 'completed' WHERE id = ?",
            (json.dumps(new_winners), json.dumps(previous), int(gw["id"])),
        )
        gw["winners"] = new_winners
        gw["previous_winners"] = previous

        await self.cog.announce_result(guild, gw, new_winners, cfg, reroll=True)

        # Winner tickets for newly selected winners (skips anyone who already has one)
        created = await self.cog._create_winner_tickets_for(guild, gw, new_winners, cfg)

        await self.cog.bot.log_event(
            guild, "giveaway_rerolled",
            f"Giveaway **#{gw['id']}** ({gw['prize']}) rerolled by {user.mention}. "
            f"New winners: {', '.join(f'<@{w}>' for w in new_winners)}.",
            fields=[("Giveaway", f"#{gw['id']} — {gw['prize']}"), ("New winners", ", ".join(f"<@{w}>" for w in new_winners) or "—")], actor_id=str(gw['host_id']), activity_kind='giveaway',
        )
        await self.cog.bot.storage.sync_database()
        await interaction.followup.send(
            f"🔁 Giveaway **#{gw['id']}** rerolled. New winners: {', '.join(f'<@{w}>' for w in new_winners)}."
            + (f" Created {len(created)} winner ticket(s)." if created else ""),
            ephemeral=True,
        )

    @app_commands.command(name="end", description="End an active giveaway manually")
    @app_commands.describe(giveaway="Giveaway ID or message link")
    async def gw_end(self, interaction: discord.Interaction, giveaway: str):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("Not in a guild.", ephemeral=True)
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member) or not self.cog._can_manage(user, cfg, "end"):
            return await interaction.response.send_message(
                "❌ You do not have permission to end giveaways.", ephemeral=True
            )
        gw = await self.cog._find_giveaway(giveaway)
        if gw is None or str(gw["guild_id"]) != str(guild.id):
            return await interaction.response.send_message("Giveaway not found.", ephemeral=True)
        if gw["status"] != "active":
            return await interaction.response.send_message(
                "That giveaway has already ended.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        winners, status = await self.cog.complete_giveaway(guild, gw, cfg)
        await interaction.followup.send(
            embed=discord.Embed(
                title="🏁 Giveaway Ended",
                description=f"Giveaway **#{gw['id']}** ({gw['prize']}) ended manually.",
                color=EMBED_BRAND_PURPLE,
            ).add_field(
                name="🏆 Winners",
                value="\n".join(f"• <@{w}>" for w in winners) or "No eligible winners.",
                inline=False,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="info", description="Show information about a giveaway")
    @app_commands.describe(giveaway="Giveaway ID or message link")
    async def gw_info(self, interaction: discord.Interaction, giveaway: str):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("Not in a guild.", ephemeral=True)
        cfg = await load_config(self.cog.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not self.cog._can_manage(interaction.user, cfg, "creator"):
            return await interaction.response.send_message("You do not have permission to view giveaway details.", ephemeral=True)
        gw = await self.cog._find_giveaway(giveaway)
        if gw is None or str(gw["guild_id"]) != str(guild.id):
            return await interaction.response.send_message("Giveaway not found.", ephemeral=True)
        participants = json.loads(gw["participants"] or "[]")
        winners = json.loads(gw["winners"] or "[]")
        previous = json.loads(gw["previous_winners"] or "[]")
        winner_tickets = json.loads(gw.get("winner_tickets") or "{}")
        embed = discord.Embed(
            title=f"🎁 Giveaway #{gw['id']} — {gw['prize']}",
            description=f"Host: {gw['host_name'] or gw['host_id']}",
            color=EMBED_BRAND_PURPLE,
        )
        embed.add_field(name="Status", value=gw["status"], inline=True)
        embed.add_field(name="Winners", value=str(gw["winner_count"]), inline=True)
        embed.add_field(name="Duration", value=fmt_duration(int(gw["duration"])), inline=True)
        embed.add_field(name="Participants", value=str(len(participants)), inline=True)
        embed.add_field(name="Ends", value=gw["ends_at"] or "—", inline=True)
        if participants:
            shown = "\n".join(f"• <@{p}>" for p in participants[:20])
            if len(participants) > 20:
                shown += f"\n… and {len(participants) - 20} more"
            embed.add_field(name="Participant list", value=shown, inline=False)
        if winners:
            embed.add_field(name="🏆 Winners", value="\n".join(f"• <@{w}>" for w in winners), inline=False)
        if previous:
            embed.add_field(name="Previous winners", value="\n".join(f"• <@{w}>" for w in previous), inline=False)
        if winner_tickets:
            embed.add_field(
                name="Winner tickets",
                value="\n".join(f"• <@{w}> → <#{t.get('channel_id')}>" for w, t in winner_tickets.items()),
                inline=False,
            )
        if gw.get("requirements"):
            embed.add_field(name="📝 Requirements", value=gw["requirements"], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)



async def setup(bot):
    await bot.add_cog(Giveaways(bot))
