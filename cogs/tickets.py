"""Ticket system.

* Two separate panels: General Support + Staff Report.
* Automatic transcripts, logging, DM delivery, archiving/deletion.
* /close, /ticket add|remove|rename|claim|transcript|info
* Separate ticket blacklist: /ticket blacklist add|remove|list|check
"""
from __future__ import annotations

import io
import json
import asyncio
import logging
from typing import Optional

import discord
from discord import app_commands, ui
from discord.ext import commands

from core.branding import EMBED_BRAND_PURPLE
from core.ticket_permissions import category_ticket_overwrites, grant_ticket_access
from core.category_refresh import snapshot as category_overwrite_snapshot, dump as dump_category_snapshot
from core.category_refresh_privacy import private_report_map
from core.checks import is_owner_or_admin, member_has_any_role, manager_plus_roles, is_manager_plus, is_high_staff_plus, high_staff_plus_roles, winner_high_roles, is_winner_high_staff
from core.config_store import load_config, save_config
from core.database import Database, now_iso, now_epoch
from core.channel_recovery import find_marked_channels
from core.ticket_restore import restore_history
from core.blacklists import blocked_by_role, update_role, view as view_blacklist, notify_user
from core.interaction_errors import SafeView, SafeModal
from core.utils import build_transcript, sanitize_channel_name, unique_channel_name

log = logging.getLogger("tickets")

TICKET_TYPE_GENERAL = "general"
TICKET_TYPE_STAFF_REPORT = "staff_report"
TICKET_TYPE_WINNER = "winner"


def _bounded_lines(lines, limit=3900):
    text='\n'.join(lines)
    if len(text)<=limit:return text
    if limit<=1:return '…'[:limit]
    cut=text[:limit-1]
    if '\n' in cut:
        cut=cut.rsplit('\n',1)[0]
    if not cut:cut=text[:limit-1]
    return cut.rstrip()+'…'


STATUS_OPEN = "open"
STATUS_CLOSED = "closed"


# --------------------------------------------------------------------------- #
# Permission helpers
# --------------------------------------------------------------------------- #
def can_manage_ticket(member: discord.Member, cfg: dict) -> bool:
    """Authorised staff: admin/owner, manager roles, high staff, staff team,
    ticket manager roles."""
    if is_high_staff_plus(member, cfg):
        return True
    roles = cfg["roles"]
    ids = (
        roles["manager_role_ids"]
        + roles["high_staff_role_ids"]
        + roles["staff_team_role_ids"]
        + roles["ticket_manager_role_ids"]
    )
    return member_has_any_role(member, ids)


def can_close_ticket(member: discord.Member, cfg: dict) -> bool:
    if is_high_staff_plus(member, cfg):
        return True
    roles = cfg["roles"]
    ids = (
        roles["ticket_close_role_ids"]
        + roles["manager_role_ids"]
        + roles["high_staff_role_ids"]
        + roles["staff_team_role_ids"]
    )
    return member_has_any_role(member, ids)


def ticket_value(ticket,key,default=None):
    try:return ticket[key]
    except (KeyError,IndexError,TypeError):return default


def is_manager_only_ticket(ticket):
    return bool(ticket_value(ticket,'reopened_manager_only',0))


async def fresh_managed_channel(db,guild,channel,ticket,*,for_close=False):
    """Avoid stale gateway overwrites after a managed refresh.

    Unenrolled historical tickets retain their existing behaviour. A pending
    claimed refresh must be resolved before unclaim or closure so its saved
    claim snapshot cannot be applied against an unknown Discord state.
    """
    row=await db.fetchone('SELECT * FROM ticket_category_refresh WHERE guild_id=? AND ticket_id=?',(str(guild.id),ticket['id']))
    if not row:return channel,None
    if row['state']!='ready' and (not for_close or row['pending_claim_before'] is not None):
        return None,'A permission refresh needs manager review before this action.'
    if row['channel_id']!=str(channel.id):return None,'Ticket channel does not match its permission registry; ask a manager to review it.'
    try:fresh=await guild.fetch_channel(channel.id)
    except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
        return None,'Cannot fetch current channel permissions; no changes were made.'
    if not isinstance(fresh,discord.TextChannel) or fresh.guild.id!=guild.id or fresh.id!=channel.id:
        return None,'Cannot verify the current ticket channel; no changes were made.'
    return fresh,None


def sensitive_manager_roles(guild, cfg):
    # A configured Staff/High Staff role is not elevated merely by an
    # unfortunate Discord role ordering, and @everyone is never a grant.
    roles=cfg['roles']
    lower=set(roles['staff_team_role_ids']+roles['high_staff_role_ids'])-set(roles['manager_role_ids'])
    everyone=getattr(getattr(guild,'default_role',None),'id',None)
    return [r for r in manager_plus_roles(guild,cfg) if str(r.id) not in lower and r.id!=everyone]


def sensitive_manager(member, cfg):
    guild=member.guild
    cached=getattr(guild,'get_member',lambda _:None)(member.id)
    perms=getattr(member,'guild_permissions',None) or getattr(cached,'guild_permissions',None)
    if member.id==guild.owner_id or getattr(perms,'administrator',False):return True
    everyone=str(getattr(getattr(guild,'default_role',None),'id',''))
    direct=[str(r) for r in cfg['roles']['manager_role_ids'] if str(r)!=everyone]
    return member_has_any_role(member,direct+[str(r.id) for r in sensitive_manager_roles(guild,cfg)])


def can_manage_specific_ticket(member: discord.Member, cfg: dict, ticket, *, closing: bool = False) -> bool:
    if is_manager_only_ticket(ticket):return sensitive_manager(member,cfg)
    # Reports are restricted even if a server accidentally grants Staff channel access.
    if ticket['ticket_type'] == TICKET_TYPE_STAFF_REPORT:
        return sensitive_manager(member, cfg)
    return can_close_ticket(member, cfg) if closing else can_manage_ticket(member, cfg)


def can_claim_ticket(member: discord.Member, cfg: dict, ticket) -> bool:
    if is_manager_only_ticket(ticket):return sensitive_manager(member,cfg)
    if ticket['ticket_type'] == TICKET_TYPE_STAFF_REPORT:return sensitive_manager(member,cfg)
    if is_owner_or_admin(member.guild, member):
        return True
    return can_manage_ticket(member, cfg)


def is_ticket_creator(ticket, member: discord.Member) -> bool:
    return str(ticket["creator_id"]) == str(member.id)


def ticket_channel_base_name(cfg,user,ticket_type):
    """Shared live/test ticket naming before uniqueness and TEST labelling."""
    fmt=cfg['tickets'].get('ticket_name_format') or '{user_name}'
    try:name=fmt.format(user_id=str(user.id),user_name=user.name)
    except (KeyError,ValueError,IndexError):name=user.name
    if ticket_type==TICKET_TYPE_STAFF_REPORT and 'report' not in name.lower():name=f'report-{name}'
    return name


def make_ticket_welcome(ticket_id, subject, description, user, ticket_type, *, test=False):
    """Shared support/report presentation; tests remain unmistakably labelled."""
    prefix='🧪 TEST ' if test else ''
    embed=discord.Embed(title=f"{prefix}Ticket #{ticket_id} · {subject[:100]}",description=description[:2000] or '_No description provided._',color=0x3498db if ticket_type==TICKET_TYPE_GENERAL else 0x9b59b6)
    embed.add_field(name='👤 Opened by',value=f'{user.mention} ({user.id})',inline=False)
    embed.add_field(name='🏷️ Type',value='General Support' if ticket_type==TICKET_TYPE_GENERAL else 'Staff Report · CONFIDENTIAL',inline=True)
    embed.add_field(name='🔢 Ticket ID',value=str(ticket_id),inline=True)
    if ticket_type==TICKET_TYPE_STAFF_REPORT:
        embed.add_field(name='🔒 Confidentiality',value='The reporter, Manager+ roles, and server administrators can view this report.',inline=False)
    if test:embed.add_field(name='🧪 TEST ONLY',value='No real support case or staff report. Avoid sensitive data.',inline=False)
    embed.set_footer(text='TEST ONLY · Resolved? Use /close to close this ticket.' if test else 'Resolved? Use /close to close this ticket.')
    return embed


# --------------------------------------------------------------------------- #
# Panels
# --------------------------------------------------------------------------- #
class TicketPanelButton(ui.Button):
    def __init__(self, ticket_type: str, bot):
        if ticket_type == TICKET_TYPE_GENERAL:
            label, style, cid = "🎫 Open a Support Ticket", discord.ButtonStyle.primary, "panel:general"
        else:
            label, style, cid = "📋 Open a Staff Report", discord.ButtonStyle.danger, "panel:staff_report"
        super().__init__(label=label, style=style, custom_id=cid)
        self.ticket_type = ticket_type
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            return
        cfg = await load_config(self.bot.db, str(guild.id))
        channels = cfg["channels"]
        panel_key = "general_panel_channel_id" if self.ticket_type == TICKET_TYPE_GENERAL else "staff_panel_channel_id"
        allowed = {channels.get(panel_key)}
        if str(interaction.channel_id) not in allowed:
            return await interaction.response.send_message(
                "This button is not active in this channel.", ephemeral=True
            )
        blocked = await self.bot.db.fetchone('SELECT 1 FROM ticket_blacklist WHERE guild_id=? AND user_id=?', (str(guild.id), str(interaction.user.id)))
        if blocked or await blocked_by_role(self.bot.db, str(guild.id), 'ticket', interaction.user):
            return await interaction.response.send_message('You are blacklisted from this action.', ephemeral=True)
        rows=await self.bot.db.fetchall('SELECT * FROM ticket_panel_questions WHERE guild_id=? AND message_id=? ORDER BY position',(str(guild.id),str(interaction.message.id)))
        modal = TicketModal(self.ticket_type, self.bot, rows if rows else None)
        await interaction.response.send_modal(modal)


class PanelView(SafeView):
    def __init__(self, ticket_type: str, bot):
        super().__init__(timeout=None)
        self.add_item(TicketPanelButton(ticket_type, bot))


class OpenTicketView(SafeView):
    """Persistent controls on newly opened ticket welcome messages."""
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @ui.button(label="Request Close", style=discord.ButtonStyle.secondary, emoji="📨", custom_id="ticket:request-close")
    async def request_close(self, interaction: discord.Interaction, button: ui.Button):
        await request_ticket_close(self.bot, interaction)

    @ui.button(label="Claim", style=discord.ButtonStyle.primary, emoji="🙋", custom_id="ticket:claim")
    async def claim(self, interaction: discord.Interaction, button: ui.Button):
        group = self.bot.tree.get_command('ticket')
        await group.get_command('claim').callback(group, interaction, None)

    @ui.button(label="Close Ticket", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="ticket:close")
    async def close_ticket(self, interaction: discord.Interaction, button: ui.Button):
        cog = self.bot.get_cog('Tickets')
        await Tickets.handle_close.callback(cog, interaction, None)


async def request_ticket_close(bot, interaction):
    cog = bot.get_cog('Tickets')
    ticket, guild, channel = await cog._ticket_or_error(interaction)
    if ticket is None: return
    if ticket['status'] != STATUS_OPEN:
        return await interaction.response.send_message('This ticket is already closed.', ephemeral=True)
    if is_manager_only_ticket(ticket):
        return await interaction.response.send_message('This recreated ticket is Manager-only, so its opener cannot receive a close request. Managers can use /close.',ephemeral=True)
    cfg = await load_config(cog.db, str(guild.id))
    member = interaction.user
    if str(member.id) == str(ticket['creator_id']):
        return await interaction.response.send_message('The ticket opener cannot request closure of their own ticket. Another authorised staff member must request it.', ephemeral=True)
    if not isinstance(member, discord.Member) or not can_manage_specific_ticket(member, cfg, ticket, closing=True):
        return await interaction.response.send_message('You cannot request closure for this ticket.', ephemeral=True)
    await interaction.response.defer(ephemeral=True, thinking=True)
    async with cog._close_locks.setdefault(channel.id, asyncio.Lock()):
        due = now_epoch() + 24 * 60 * 60
        changed = await cog.db.execute_changed("UPDATE tickets SET close_due_at=?,close_requested_by=? WHERE id=? AND status='open' AND close_due_at IS NULL", (due, str(member.id), ticket['id']))
        if not changed:
            return await interaction.followup.send('A close request is already pending or the ticket is closed; its deadline was not reset.', ephemeral=True)
        try:
            message = await channel.send(f"<@{ticket['creator_id']}> A staff member has requested closure. Press **Close my ticket** below to close it now, or the bot will close it automatically <t:{due}:R>. Staff can cancel the request before then.", view=CloseRequestView(bot), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=int(ticket['creator_id']))], replied_user=False))
            await cog.db.execute_changed("UPDATE tickets SET close_request_message_id=? WHERE id=? AND status='open' AND close_due_at=?", (str(message.id), ticket['id'], due))
        except discord.HTTPException:
            await cog.db.execute("UPDATE tickets SET close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL WHERE id=? AND status='open' AND close_due_at=?", (ticket['id'], due))
            log.exception('Could not post close request for ticket %s', ticket['id'])
            return await interaction.followup.send('Could not post the close request. Check my Send Messages permission.', ephemeral=True)
        await interaction.followup.send('Close request posted. The ticket will automatically close after 24 hours.', ephemeral=True)

class CloseRequestView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @ui.button(label="Close my ticket", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="ticket:creator-close")
    async def confirm_close(self, interaction: discord.Interaction, button: ui.Button):
        cog = self.bot.get_cog('Tickets')
        ticket, guild, channel = await cog._ticket_or_error(interaction)
        if ticket is None: return
        if ticket['status'] != STATUS_OPEN or ticket['close_due_at'] is None:
            return await interaction.response.send_message('There is no active close request for this ticket.', ephemeral=True)
        if str(interaction.user.id) != str(ticket['creator_id']):
            return await interaction.response.send_message('Only the member who opened this ticket can use this button to close it now. Staff can use the normal ticket Close button.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await cog.close_ticket(guild, channel, interaction.user, 'Closed by the ticket opener from a close request', expected_due=ticket['close_due_at'])
        await interaction.followup.send(result, ephemeral=True)



async def checked_closed_ticket(bot, interaction):
    cog = bot.get_cog('Tickets')
    ticket, guild, channel = await cog._ticket_or_error(interaction)
    if ticket is None: return None
    cfg = await load_config(cog.db, str(guild.id))
    if not isinstance(interaction.user, discord.Member) or not can_manage_specific_ticket(interaction.user, cfg, ticket, closing=True):
        await interaction.response.send_message('You do not have permission to manage this closed ticket.', ephemeral=True)
        return None
    if ticket['status'] != STATUS_CLOSED:
        await interaction.response.send_message('Close the ticket first.', ephemeral=True)
        return None
    return cog, ticket, channel


class DeleteConfirmation(SafeView):
    def __init__(self, bot, requester_id):
        super().__init__(timeout=60)
        self.bot, self.requester_id = bot, requester_id

    @ui.button(label="Confirm Delete", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        if interaction.user.id != self.requester_id:
            return await interaction.response.send_message('Only the person who requested deletion can confirm.', ephemeral=True)
        result = await checked_closed_ticket(self.bot, interaction)
        if result is None: return
        cog, ticket, channel = result
        await interaction.response.send_message('Deleting the ticket channel…', ephemeral=True)
        try:
            await channel.delete(reason=f"Ticket #{ticket['id']} deleted by {interaction.user}")
        except discord.HTTPException:
            log.exception('Failed to delete ticket channel')
            await interaction.followup.send('Could not delete the channel. Check Manage Channels permission.', ephemeral=True)

    @ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        if interaction.user.id != self.requester_id:
            return await interaction.response.send_message('Only the requester can cancel.', ephemeral=True)
        await interaction.response.edit_message(content='Deletion cancelled.', view=None)


class ClosedTicketView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @ui.button(label="Reopen Ticket", style=discord.ButtonStyle.success, emoji="🔓", custom_id="ticket:reopen")
    async def reopen_ticket(self, interaction: discord.Interaction, button: ui.Button):
        cog=self.bot.get_cog('Tickets')
        await cog.reopen_ticket_interaction(interaction)

    @ui.button(label="Delete Ticket", style=discord.ButtonStyle.danger, emoji="🗑️", custom_id="ticket:delete")
    async def delete_ticket(self, interaction: discord.Interaction, button: ui.Button):
        result = await checked_closed_ticket(self.bot, interaction)
        if result is None: return
        await interaction.response.send_message('Permanently delete this channel? The locally saved transcript remains.', view=DeleteConfirmation(self.bot, interaction.user.id), ephemeral=True)



class LegacyTranscriptView(SafeView):
    """Answer old buttons if message migration could not edit them."""
    def __init__(self):
        super().__init__(timeout=None)

    @ui.button(label="Send Transcript", style=discord.ButtonStyle.secondary, custom_id="ticket:send-transcript")
    async def old_transcript(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.send_message('This button has been retired. Transcripts are sent automatically when applicable.', ephemeral=True)


class TicketModal(SafeModal):
    def __init__(self, ticket_type: str, bot, questions=None, *, test=False):
        title="Open a Ticket" if ticket_type == TICKET_TYPE_GENERAL else "Open a Staff Report"
        super().__init__(title=("TEST — " + title) if test else title)
        self.ticket_type=ticket_type;self.bot=bot;self.custom_questions=bool(questions);self.test=test
        if not questions:
            self.subject=discord.ui.TextInput(label='Subject',required=True,max_length=100,placeholder='What do you need help with?')
            self.description=discord.ui.TextInput(label='Description',style=discord.TextStyle.paragraph,required=False,max_length=2000)
            self.add_item(self.subject);self.add_item(self.description)
        else:
            for q in questions:
                long_form=any(word in q['label'].casefold() for word in ('guide','rules','training','responsibilit','materials'))
                self.add_item(discord.ui.TextInput(label=q['label'],style=discord.TextStyle.paragraph if q['style']=='paragraph' or long_form else discord.TextStyle.short,required=bool(q['required']),max_length=q['max_length']))
    async def on_submit(self,interaction:discord.Interaction):
        if self.custom_questions:
            answers=[(item.label,item.value.strip()) for item in self.children]
            if any((item.required and not item.value.strip()) or len(item.value)>item.max_length for item in self.children):
                return await interaction.response.send_message('Please fill in the required fields and respect their maximum lengths.',ephemeral=True)
            description='\n\n'.join(f"**{discord.utils.escape_markdown(label)}**\n{value or '—'}" for label,value in answers)
            if len(description)>2000: return await interaction.response.send_message('The combined answers are too long. Please keep them under 2,000 characters in total.',ephemeral=True)
            subject=(next((value for _,value in answers if value),'Ticket')[:100])
        else:
            subject=self.subject.value;description=self.description.value
        if self.test:
            await self.bot.get_cog('TestTickets').create(interaction,self.ticket_type,subject,description)
        else:
            await self.bot.handle_ticket_open(interaction,self.ticket_type,subject,description)


# --------------------------------------------------------------------------- #
# /ticket blacklist group (module-level group instance)
# --------------------------------------------------------------------------- #
class TicketBlacklist(app_commands.Group):
    @app_commands.command(name="view", description="View blacklisted users and roles")
    async def bl_view(self, interaction: discord.Interaction):
        await view_blacklist(self.cog, interaction, "ticket")

    @app_commands.command(name="add-role", description="Blacklist a role")
    async def bl_add_role(self, interaction: discord.Interaction, role: discord.Role, reason: Optional[str] = None):
        await update_role(self.cog, interaction, role, reason, "ticket", True)

    @app_commands.command(name="remove-role", description="Remove a role from the blacklist")
    async def bl_remove_role(self, interaction: discord.Interaction, role: discord.Role):
        await update_role(self.cog, interaction, role, None, "ticket", False)

    @app_commands.command(name="add", description="Blacklist a user from opening tickets")
    @app_commands.describe(user="The user to blacklist", reason="Reason (optional)")
    async def bl_add(self, interaction: discord.Interaction, user: Optional[discord.User] = None, reason: Optional[str] = None, role: Optional[discord.Role] = None):
        if (user is None) == (role is None):
            return await interaction.response.send_message("Choose either a user or a role.", ephemeral=True)
        if role is not None:
            return await update_role(self.cog, interaction, role, reason, "ticket", True)
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage_ticket_blacklist(user_member, cfg):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage the ticket blacklist.", ephemeral=True
            )
        if cfg["blacklists"].get("reason_mandatory", True) and not reason:
            return await interaction.response.send_message(
                "⚠️ A reason is mandatory for this blacklist.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.db.execute(
            """INSERT INTO ticket_blacklist (guild_id, user_id, reason, staff_id, added_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                   reason = excluded.reason, staff_id = excluded.staff_id, added_at = excluded.added_at""",
            (
                str(interaction.guild.id), str(user.id), reason,
                str(interaction.user.id), now_iso(),
            ),
        )
        dm_delivered = await notify_user(user, interaction.guild, "ticket", reason)
        if cfg["blacklists"].get("log_actions", True):
            await self.cog.bot.log_event(
                interaction.guild, "blacklist_added",
                f"User {user.mention} ({user.id}) blacklisted from tickets by {interaction.user.mention}. "
                f"Reason: {reason or '—'}. DM: {'delivered' if dm_delivered else 'failed'}",
                channel_id=cfg["blacklists"].get("log_channel_id"),
            )
        await self.cog.bot.storage.sync_database()
        await interaction.followup.send(
            f"🚫 {user.mention} added to the ticket blacklist. " + ("DM delivered." if dm_delivered else "DM failed; they may have DMs closed."), ephemeral=True
        )

    @app_commands.command(name="remove", description="Remove a user from the ticket blacklist")
    @app_commands.describe(user="The user to un-blacklist")
    async def bl_remove(self, interaction: discord.Interaction, user: Optional[discord.User] = None, role: Optional[discord.Role] = None):
        if (user is None) == (role is None):
            return await interaction.response.send_message("Choose either a user or a role.", ephemeral=True)
        if role is not None:
            return await update_role(self.cog, interaction, role, None, "ticket", False)
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage_ticket_blacklist(user_member, cfg):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage the ticket blacklist.", ephemeral=True
            )
        row = await self.cog.db.fetchone(
            "SELECT 1 FROM ticket_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(interaction.guild.id), str(user.id)),
        )
        if not row:
            return await interaction.response.send_message(
                "That user is not on the ticket blacklist.", ephemeral=True
            )
        await self.cog.db.execute(
            "DELETE FROM ticket_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(interaction.guild.id), str(user.id)),
        )
        if cfg["blacklists"].get("log_actions", True):
            await self.cog.bot.log_event(
                interaction.guild, "blacklist_removed",
                f"User {user.mention} ({user.id}) removed from the ticket blacklist by {interaction.user.mention}.",
                channel_id=cfg["blacklists"].get("log_channel_id"),
            )
        await self.cog.bot.storage.sync_database()
        await interaction.response.send_message(
            f"✅ Removed {user.mention} from the ticket blacklist.", ephemeral=True
        )

    @app_commands.command(name="list", description="List ticket-blacklisted users")
    async def bl_list(self, interaction: discord.Interaction):
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage_ticket_blacklist(user_member, cfg):
            return await interaction.response.send_message(
                "❌ You do not have permission to view the ticket blacklist.", ephemeral=True
            )
        rows = await self.cog.db.fetchall(
            "SELECT * FROM ticket_blacklist WHERE guild_id = ? ORDER BY added_at DESC",
            (str(interaction.guild.id),),
        )
        if not rows:
            return await interaction.response.send_message(
                "The ticket blacklist is empty.", ephemeral=True
            )
        embeds = []
        for i in range(0, len(rows), 10):
            chunk = rows[i : i + 10]
            embeds.append(
                discord.Embed(
                    title=f"Ticket Blacklist ({len(rows)} entries)",
                    description="\n".join(
                        f"• <@{r['user_id']}> — {r['reason'] or 'no reason'} (added {r['added_at']})"
                        for r in chunk
                    ),
                    color=0x9b59b6,
                )
            )
        await interaction.response.send_message(embeds=embeds, ephemeral=True)

    @app_commands.command(name="check", description="Check a user's ticket blacklist status")
    @app_commands.describe(user="The user to check")
    async def bl_check(self, interaction: discord.Interaction, user: discord.User):
        cfg = await load_config(self.cog.db, str(interaction.guild.id))
        user_member = interaction.user
        if not isinstance(user_member, discord.Member) or not self.cog._can_manage_ticket_blacklist(user_member, cfg):
            return await interaction.response.send_message(
                "❌ You do not have permission to check the ticket blacklist.", ephemeral=True
            )
        row = await self.cog.db.fetchone(
            "SELECT * FROM ticket_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(interaction.guild.id), str(user.id)),
        )
        member = interaction.guild.get_member(user.id)
        if not row and member is None:
            try:
                member = await interaction.guild.fetch_member(user.id)
            except discord.HTTPException:
                return await interaction.response.send_message("Cannot verify this user's roles in the server.", ephemeral=True)
        if not row and await blocked_by_role(self.cog.db, str(interaction.guild.id), 'ticket', member):
            return await interaction.response.send_message(f"{user.mention} is blocked by a blacklisted role.", ephemeral=True)
        if row:
            embed = discord.Embed(
                title="🚫 Ticket Blacklisted",
                description=f"{user.mention} is **blacklisted** from opening tickets.",
                color=0xe74c3c,
            )
            embed.add_field(name="Reason", value=row["reason"] or "—", inline=False)
            embed.add_field(name="Added by", value=row["staff_id"], inline=False)
            embed.add_field(name="Added at", value=row["added_at"], inline=False)
        else:
            embed = discord.Embed(
                title="✅ Not Ticket Blacklisted",
                description=f"{user.mention} can open tickets.",
                color=0x2ecc71,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)


ticket_blacklist = TicketBlacklist(name="blacklist", description="Manage the ticket blacklist")


# --------------------------------------------------------------------------- #
# /ticket group (add|remove|rename|claim|transcript|info + blacklist)
# --------------------------------------------------------------------------- #
from cogs.ticket_ping import PingGroup, category_ping_roles

class ReopenGroup(app_commands.Group):
    def __init__(self,cog):
        super().__init__(name='reopen',description='Reopen a ticket by its ID')
        self.cog=cog

    @app_commands.command(name='ticket',description='Reopen a closed ticket by ID (Manager+)')
    @app_commands.describe(ticket_id='The original ticket ID, not the channel ID')
    async def ticket(self,interaction:discord.Interaction,ticket_id:int):
        await self.cog.reopen_by_id(interaction,ticket_id)


class TicketGroup(app_commands.Group):
    TicketBlacklist = ticket_blacklist
    ping = PingGroup(name="ping", description="Configure ticket notification roles")

    def __init__(self, **kwargs):
        cog = kwargs.pop("cog", None)
        super().__init__(**kwargs)
        self.cog = cog
        for child in self._children.values():
            if isinstance(child, app_commands.Group):
                child.cog = cog

    @app_commands.command(name="history", description="View this ticket's close and reopen history")
    async def history(self,interaction:discord.Interaction):
        ticket,guild,channel=await self.cog._ticket_or_error(interaction)
        if ticket is None: return
        cfg=await load_config(self.cog.db,str(guild.id))
        if not isinstance(interaction.user,discord.Member) or not can_manage_specific_ticket(interaction.user,cfg,ticket,closing=True):
            return await interaction.response.send_message('Only authorised ticket staff can view this history.',ephemeral=True)
        rows=await self.cog.db.fetchall('SELECT action,actor_id,actual_actor_id,occurred_at FROM ticket_status_history WHERE guild_id=? AND ticket_id=? ORDER BY id DESC LIMIT 20',(str(guild.id),ticket['id']))
        lines=[f"{r['occurred_at']} · {r['action'].title()} · " + (f"<@{r['actor_id']}>" if r['actor_id'] else 'Unknown actor') + (f" · confirmed by <@{r['actual_actor_id']}>" if r['actual_actor_id'] and r['actual_actor_id']!=r['actor_id'] else '') for r in rows]
        embed=discord.Embed(title=f"Ticket #{ticket['id']} · close and reopen history",description='\n'.join(lines) or 'No recorded close or reopen events yet.',color=discord.Color.blurple())
        embed.set_footer(text='Latest 20 events; history starts with this update. Earlier events may not be available.')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="search", description="Privately search a member's ticket history (Manager+)")
    @app_commands.describe(member="Member whose tickets to find", status="Filter by open or closed status")
    @app_commands.choices(status=[
        app_commands.Choice(name="All tickets", value="all"),
        app_commands.Choice(name="Open tickets", value="open"),
        app_commands.Choice(name="Closed tickets", value="closed"),
    ])
    async def search(self, interaction: discord.Interaction, member: discord.Member,
                     status: app_commands.Choice[str] = None):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("This command is only available inside a server.", ephemeral=True)
        cfg = await load_config(self.cog.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not sensitive_manager(interaction.user, cfg):
            return await interaction.response.send_message("Only Manager+ (excluding explicitly lower staff roles) and Discord administrators can search ticket history.", ephemeral=True)

        status_value = status.value if status else "all"
        if status_value not in {"all", "open", "closed"}:
            return await interaction.response.send_message("Choose all, open, or closed tickets.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        base_query = (
            "SELECT id,channel_id,ticket_type,subject,status,created_at "
            "FROM tickets WHERE guild_id=? AND creator_id=? AND is_test=0"
        )
        params = [str(guild.id), str(member.id)]
        if status_value != "all":
            base_query += " AND status=?"
            params.append(status_value)
        rows = await self.cog.db.fetchall(base_query + " ORDER BY id DESC LIMIT 21", tuple(params))
        shown = rows[:20]
        type_labels = {
            TICKET_TYPE_GENERAL: "Support",
            TICKET_TYPE_STAFF_REPORT: "Staff report",
            TICKET_TYPE_WINNER: "Giveaway winner",
        }
        lines = []
        for row in shown:
            raw_channel = str(row["channel_id"] or "")
            channel_text = f"<#{raw_channel}>" if raw_channel.isascii() and raw_channel.isdigit() and 1 <= len(raw_channel) <= 24 else "deleted channel"
            subject = " ".join(str(row["subject"] or "").split())[:80]
            line = (f"**#{row['id']}** · {type_labels.get(row['ticket_type'], 'Ticket')} · "
                    f"{str(row['status']).title()} · {channel_text} · {str(row['created_at'])[:40]}"
                    + (f" · {subject}" if subject else ""))
            lines.append(line)
        description = "\n".join(lines) or "No matching tickets were found."
        if len(description) > 3900:
            description = description[:3890].rstrip() + "…"
        embed = discord.Embed(
            title=f"Ticket history for {member.display_name[:150]}",
            description=description,
            color=discord.Color.blurple(),
        )
        if len(rows) > 20:
            embed.set_footer(text="Showing the 20 most recent matches. Narrow the status filter to review a smaller set.")
        else:
            embed.set_footer(text=f"{len(rows)} matching ticket(s); test-lab tickets are excluded.")
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="stale", description="Privately list inactive open support tickets (Manager+)")
    async def stale(self, interaction: discord.Interaction, days: app_commands.Range[int, 1, 365] = 7):
        guild=interaction.guild
        if guild is None:
            return await interaction.response.send_message('This command is only available inside a server.',ephemeral=True)
        if not isinstance(days,int) or not 1<=days<=365:
            return await interaction.response.send_message('Choose an inactivity period from 1 to 365 days.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(guild.id))
        if not isinstance(interaction.user,discord.Member) or not sensitive_manager(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ (excluding explicitly lower staff roles) and Discord administrators can view the stale-ticket list.',ephemeral=True)
        cutoff=now_epoch()-days*86400
        rows=await self.cog.db.fetchall("""SELECT id,channel_id,creator_id,subject,last_activity_at,staff_id
            FROM tickets WHERE guild_id=? AND status='open' AND ticket_type=? AND is_test=0
            AND last_activity_at IS NOT NULL AND last_activity_at<=?
            ORDER BY last_activity_at ASC,id ASC LIMIT 21""",
            (str(guild.id),TICKET_TYPE_GENERAL,cutoff))
        shown=rows[:20]
        lines=[]
        for row in shown:
            channel_id=str(row['channel_id'] or '')
            channel=f'<#{channel_id}>' if channel_id.isascii() and channel_id.isdigit() and 1<=len(channel_id)<=24 else 'deleted channel'
            subject=' '.join(str(row['subject'] or '').split())
            subject=discord.utils.escape_markdown(discord.utils.escape_mentions(subject))[:70]
            claimant_id=str(row['staff_id'] or '')
            claimant=f" · claimed by `{claimant_id}`" if claimant_id.isascii() and claimant_id.isdigit() and 1<=len(claimant_id)<=24 else ''
            opener_id=str(row['creator_id'] or '')
            opener=opener_id if opener_id.isascii() and opener_id.isdigit() and 1<=len(opener_id)<=24 else 'unknown'
            activity=f"<t:{int(row['last_activity_at'])}:R>" if row['last_activity_at'] else 'unknown'
            lines.append(f"**#{row['id']}** · {channel} · opener `{opener}` · last activity {activity}{claimant}"+(f" · {subject}" if subject else ''))
        description=_bounded_lines(lines) or f'No general support tickets have been inactive for at least {days} days.'
        embed=discord.Embed(title=f'Stale support tickets · {days}+ days',description=description,color=discord.Color.blurple())
        footer=f'{len(rows)} matching ticket(s); staff reports, winner tickets and test tickets are excluded.'
        if len(rows)>20:footer='Showing 20 oldest matches. '+footer
        embed.set_footer(text=footer)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="unclaimed", description="Privately list open support tickets awaiting a claim (Manager+)")
    async def unclaimed(self, interaction: discord.Interaction):
        guild=interaction.guild
        if guild is None:
            return await interaction.response.send_message('This command is only available inside a server.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(guild.id))
        if not isinstance(interaction.user,discord.Member) or not sensitive_manager(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ (excluding explicitly lower staff roles) and Discord administrators can view unclaimed tickets.',ephemeral=True)
        rows=await self.cog.db.fetchall("""SELECT id,channel_id,creator_id,subject,created_at,last_activity_at
            FROM tickets WHERE guild_id=? AND status='open' AND ticket_type=? AND is_test=0
            AND (staff_id IS NULL OR staff_id='') AND (claim_by IS NULL OR claim_by='')
            ORDER BY COALESCE(last_activity_at,0) ASC,id ASC LIMIT 21""",
            (str(guild.id),TICKET_TYPE_GENERAL))
        lines=[]
        for row in rows[:20]:
            channel_id=str(row['channel_id'] or '')
            channel=f'<#{channel_id}>' if channel_id.isascii() and channel_id.isdigit() and 1<=len(channel_id)<=24 else 'deleted channel'
            opener_id=str(row['creator_id'] or '')
            opener=opener_id if opener_id.isascii() and opener_id.isdigit() and 1<=len(opener_id)<=24 else 'unknown'
            subject=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['subject'] or '').split())))[:70]
            created=discord.utils.escape_mentions(str(row['created_at'] or 'unknown').replace('`','')[:40])
            activity=f"<t:{int(row['last_activity_at'])}:R>" if row['last_activity_at'] else 'unknown'
            lines.append(f"**#{row['id']}** · {channel} · opener `{opener}` · opened {created} · last activity {activity}"+(f" · {subject}" if subject else ''))
        description=_bounded_lines(lines) or 'There are no unclaimed open general-support tickets.'
        embed=discord.Embed(title='Unclaimed support tickets',description=description,color=discord.Color.blurple())
        footer='Staff reports, winner tickets and test tickets are excluded.'
        if len(rows)>20:footer='Showing the 20 oldest by last activity; more matches may exist. '+footer
        else:footer=f'{len(rows)} unclaimed ticket(s). '+footer
        embed.set_footer(text=footer)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="mine",description="Privately find your recent tickets in this server")
    async def mine(self,interaction:discord.Interaction):
        guild=interaction.guild
        if guild is None or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This command is available to server members only.',ephemeral=True)
        rows=await self.cog.db.fetchall("""SELECT id,channel_id,ticket_type,subject,status,created_at
            FROM tickets WHERE guild_id=? AND creator_id=? AND is_test=0
            ORDER BY id DESC LIMIT 21""",(str(guild.id),str(interaction.user.id)))
        lines=[]
        labels={TICKET_TYPE_GENERAL:'Support',TICKET_TYPE_STAFF_REPORT:'Staff report',TICKET_TYPE_WINNER:'Giveaway winner'}
        for row in rows[:20]:
            channel_id=str(row['channel_id'] or '')
            channel=f'<#{channel_id}>' if channel_id.isascii() and channel_id.isdigit() and 1<=len(channel_id)<=24 else 'channel unavailable'
            subject=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['subject'] or '').split())))[:70]
            created=discord.utils.escape_mentions(' '.join(str(row['created_at'] or 'unknown').replace('`','').split())[:40])
            ticket_type=labels.get(row['ticket_type'],'Ticket')
            lines.append(f"**#{row['id']}** · {ticket_type} · {str(row['status']).title()} · {channel} · opened {created}"+(f" · {subject}" if subject else ''))
        description=_bounded_lines(lines) or 'No tickets were found for your account in this server.'
        embed=discord.Embed(title='Your recent tickets',description=description,color=discord.Color.blurple())
        footer='Channel access is unchanged; a link does not grant permission to view a ticket.'
        if len(rows)>20:footer='Showing your 20 most recent tickets. '+footer
        embed.set_footer(text=footer)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="reopen", description="Reopen a closed ticket (High Staff+)")
    async def reopen(self,interaction:discord.Interaction):
        await self.cog.reopen_ticket_interaction(interaction)

    @app_commands.command(name="restore-history", description="Restore saved history in a Manager-only replacement")
    async def restore_history_command(self, interaction: discord.Interaction):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None: return
        cfg = await load_config(self.cog.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not is_manager_plus(interaction.user, cfg):
            return await interaction.response.send_message('Only Manager+ or Discord administrators can restore history.', ephemeral=True)
        if ticket['status'] != STATUS_OPEN or not is_manager_only_ticket(ticket):
            return await interaction.response.send_message('Use this only in an open Manager-only replacement ticket.', ephemeral=True)
        if not getattr(getattr(self.cog.bot, 'storage', None), 'local_dir', None):
            return await interaction.response.send_message('Local transcript storage is unavailable.', ephemeral=True)
        await interaction.response.send_message('Starting restoration from the saved local transcript. Progress will be posted here; copies may be incomplete.', ephemeral=True)
        self.cog.start_history_restore(guild, channel.id, ticket['id'])

    @app_commands.command(name="resolve-restore", description="Resolve one uncertain transcript repost (Manager+)")
    @app_commands.choices(outcome=[app_commands.Choice(name='Message was sent: skip it',value='sent'), app_commands.Choice(name='Message was not sent: retry it',value='retry')])
    @app_commands.describe(outcome='Check the channel and choose whether the uncertain message exists', confirm='True only after checking; a wrong choice can skip or duplicate a message')
    async def resolve_restore(self, interaction: discord.Interaction, outcome: app_commands.Choice[str], confirm: bool):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None: return
        cfg = await load_config(self.cog.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not is_manager_plus(interaction.user, cfg):
            return await interaction.response.send_message('Only Manager+ or Discord administrators can resolve restoration.', ephemeral=True)
        if ticket['status'] != STATUS_OPEN or not is_manager_only_ticket(ticket):
            return await interaction.response.send_message('Use this only in an open Manager-only replacement ticket.', ephemeral=True)
        if not confirm or outcome.value not in ('sent', 'retry'):
            return await interaction.response.send_message('Check the channel first; confirm that your choice is correct. A wrong choice can duplicate or skip a message.', ephemeral=True)
        active = self.cog._restore_by_channel.get((int(guild.id), int(channel.id)))
        if active is not None and not active.done():
            return await interaction.response.send_message('Restoration is still running. Wait for it to finish before resolving an uncertain message.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.cog._close_locks.setdefault(channel.id, asyncio.Lock()):
            row = await self.cog.db.fetchone("SELECT * FROM ticket_restore_jobs WHERE ticket_id=? AND guild_id=? AND channel_id=? AND state='pending'", (ticket['id'],str(guild.id),str(channel.id)))
            if not row:
                return await interaction.followup.send('There is no uncertain restoration send to resolve.', ephemeral=True)
            changed = await self.cog.db.execute_changed("UPDATE ticket_restore_jobs SET next_part=next_part+?,state='ready',pending_webhook_id=NULL,updated_at=? WHERE ticket_id=? AND channel_id=? AND state='pending' AND next_part=?",(1 if outcome.value=='sent' else 0,now_iso(),ticket['id'],str(channel.id),row['next_part']))
            if not changed:
                return await interaction.followup.send('Restoration state changed. Check again.', ephemeral=True)
        await interaction.followup.send('Decision recorded. Use /ticket restore-history to resume.', ephemeral=True)

    @app_commands.command(name="cancel-close", description="Cancel a pending ticket close request")
    async def cancel_close(self, interaction: discord.Interaction):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None: return
        cfg = await load_config(self.cog.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not can_manage_specific_ticket(interaction.user,cfg,ticket,closing=True):
            return await interaction.response.send_message('Only authorised staff can cancel a close request.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.cog._close_locks.setdefault(channel.id,asyncio.Lock()):
            changed=await self.cog.db.execute_changed("UPDATE tickets SET close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL WHERE id=? AND status='open' AND close_due_at IS NOT NULL",(ticket['id'],))
        if not changed: return await interaction.followup.send('No active close request was found; the ticket may already be closed.',ephemeral=True)
        try:
            await channel.send('The close request was cancelled by staff. This ticket will not be automatically closed from that request.',allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning('Could not post close cancellation in %s',channel.id)
        await self.cog.bot.log_event(guild,'ticket_close_cancelled',f"Close request for ticket #{ticket['id']} cancelled by <@{interaction.user.id}>.")
        await interaction.followup.send('Close request cancelled.',ephemeral=True)

    @app_commands.command(name='question-set',description='Add or replace a question on a ticket panel')
    @app_commands.choices(style=[app_commands.Choice(name='Short text',value='short'),app_commands.Choice(name='Paragraph',value='paragraph')])
    @app_commands.describe(message_id='Ticket panel message ID',position='Question position, 1 to 5',label='Question label',required='Whether an answer is required',max_length='Maximum characters, 1 to 1000')
    async def question_set(self,interaction:discord.Interaction,message_id:str,position:int,label:str,style:app_commands.Choice[str],required:bool,max_length:int):
        guild=interaction.guild
        if not guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(guild.id))
        if not is_manager_plus(interaction.user,cfg):return await interaction.response.send_message('Only Manager+ can edit ticket panel questions.',ephemeral=True)
        if not message_id.isdigit() or not 1<=position<=5 or not label.strip() or len(label)>45 or style.value not in ('short','paragraph') or not 1<=max_length<=1000:
            return await interaction.response.send_message('Use a message ID, position 1–5, label up to 45 characters, and maximum length 1–1000.',ephemeral=True)
        ids={str(cfg['tickets'].get('panel_message_general')),str(cfg['tickets'].get('panel_message_staff'))}
        if message_id not in ids:return await interaction.response.send_message('That is not one of the currently configured ticket panel messages. Use its message ID.',ephemeral=True)
        await self.cog.db.execute('INSERT INTO ticket_panel_questions VALUES(?,?,?,?,?,?,?) ON CONFLICT(guild_id,message_id,position) DO UPDATE SET label=excluded.label,style=excluded.style,required=excluded.required,max_length=excluded.max_length',(str(guild.id),message_id,position,label.strip(),style.value,int(required),max_length))
        await self.cog.bot.log_event(guild,'ticket_panel_questions_changed',f'<@{interaction.user.id}> updated question {position} on ticket panel {message_id}.')
        await interaction.response.send_message('Question saved for this panel. Up to five questions are supported; combined answers must fit 2,000 characters.',ephemeral=True)
    @app_commands.command(name='question-remove',description='Remove a question from a ticket panel')
    async def question_remove(self,interaction:discord.Interaction,message_id:str,position:int):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg):return await interaction.response.send_message('Only Manager+ can edit ticket panel questions.',ephemeral=True)
        changed=await self.cog.db.execute_changed('DELETE FROM ticket_panel_questions WHERE guild_id=? AND message_id=? AND position=?',(str(interaction.guild.id),message_id,position))
        if changed:await self.cog.bot.log_event(interaction.guild,'ticket_panel_questions_changed',f'<@{interaction.user.id}> removed question {position} from panel {message_id}.')
        await interaction.response.send_message('Question removed. If no custom questions remain, the default form is used.' if changed else 'Question not found.',ephemeral=True)
    @app_commands.command(name='question-list',description='List questions configured for a ticket panel')
    async def question_list(self,interaction:discord.Interaction,message_id:str):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server only.',ephemeral=True)
        cfg=await load_config(self.cog.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg):return await interaction.response.send_message('Only Manager+ can view panel questions.',ephemeral=True)
        rows=await self.cog.db.fetchall('SELECT * FROM ticket_panel_questions WHERE guild_id=? AND message_id=? ORDER BY position',(str(interaction.guild.id),message_id))
        text='\n'.join(f"{r['position']}. {discord.utils.escape_markdown(r['label'])} · {r['style']} · {'required' if r['required'] else 'optional'} · max {r['max_length']}" for r in rows) or 'Default Subject and Description form.'
        await interaction.response.send_message(embed=discord.Embed(title='Panel questions',description=text),ephemeral=True)

    @app_commands.command(name="panel", description="Post a ticket panel in a channel")
    @app_commands.describe(panel_type="Choose the panel to post", channel="Defaults to the current channel")
    @app_commands.choices(panel_type=[
        app_commands.Choice(name="General Support", value="general"),
        app_commands.Choice(name="Staff Report", value="staff_report"),
    ])
    async def panel(self, interaction: discord.Interaction, panel_type: app_commands.Choice[str], channel: Optional[discord.TextChannel] = None):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("This command is for server members.", ephemeral=True)
        cfg = await load_config(self.cog.db, str(guild.id))
        if not is_manager_plus(interaction.user, cfg):
            return await interaction.response.send_message("Only Manager+ and administrators can post ticket panels.", ephemeral=True)
        destination = channel or interaction.channel
        if not isinstance(destination, discord.TextChannel):
            return await interaction.response.send_message("Choose a server text channel for the panel.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        kind = panel_type.value
        cfg = await load_config(self.cog.db, str(guild.id))
        key = "general_panel_channel_id" if kind == TICKET_TYPE_GENERAL else "staff_panel_channel_id"
        msg_key = "panel_message_general" if kind == TICKET_TYPE_GENERAL else "panel_message_staff"
        embed = self.cog.make_panel_embed(kind)
        try:
            message = await destination.send(embed=embed, view=PanelView(kind, self.cog.bot))
        except discord.HTTPException:
            log.exception("Could not post ticket panel")
            return await interaction.followup.send("Could not post the panel. Check the bot can view and send messages and embed links in that channel.", ephemeral=True)
        cfg["channels"][key] = str(destination.id)
        cfg["tickets"][msg_key] = str(message.id)
        await save_config(self.cog.db, str(guild.id), cfg)
        await self.cog.bot.log_event(guild, "config_changed", f"{interaction.user.mention} posted the {kind} ticket panel in {destination.mention}.")
        await interaction.followup.send(f"Panel posted in {destination.mention}. Panel message ID: `{message.id}`. Configure questions with /ticket question-set and categories and staff roles with /config tickets.", ephemeral=True)

    @app_commands.command(name="controls", description="Post ticket action buttons in this ticket")
    async def controls(self, interaction: discord.Interaction):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None: return
        cfg = await load_config(self.cog.db, str(guild.id))
        if not isinstance(interaction.user, discord.Member) or not is_manager_plus(interaction.user, cfg):
            return await interaction.response.send_message("Only Manager+ and administrators can post ticket controls.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.cog._close_locks.setdefault(channel.id,asyncio.Lock()):
            ticket=await self.cog._get_ticket_from_channel(guild,channel.id)
            if not ticket:return await interaction.followup.send('Ticket no longer exists.',ephemeral=True)
            if ticket['status']==STATUS_CLOSED:
                pending=await self.cog.db.fetchone("""SELECT 1 FROM winner_deadline_archive_jobs WHERE guild_id=? AND ticket_id=? AND channel_id=?
                    AND state IN ('pending','applying','archived','sending_controls') LIMIT 1""",(str(guild.id),ticket['id'],str(channel.id)))
                if pending:return await interaction.followup.send('An automatic winner archive is still in progress. Wait or use /winner-deadline pause-archive before posting controls manually.',ephemeral=True)
            view = OpenTicketView(self.cog.bot) if ticket['status'] == STATUS_OPEN else ClosedTicketView(self.cog.bot)
            await channel.send(embed=discord.Embed(title="Ticket controls", description="Choose an action below.", color=0x5865f2), view=view)
        await interaction.followup.send("Ticket controls posted.", ephemeral=True)

    @app_commands.command(name="add", description="Add a member to this ticket")
    @app_commands.describe(member="The member to add")
    async def add_member(self, interaction: discord.Interaction, member: discord.Member):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)
        if not can_manage_specific_ticket(user, cfg, ticket):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage this ticket.", ephemeral=True
            )
        if ticket["status"] != STATUS_OPEN:
            return await interaction.response.send_message("This ticket is closed.", ephemeral=True)
        if is_manager_only_ticket(ticket):
            return await interaction.response.send_message('Adding users to a manager-only recreated ticket is disabled.',ephemeral=True)
        if ticket["ticket_type"] == TICKET_TYPE_STAFF_REPORT:
            return await interaction.response.send_message("Adding users to confidential staff reports is disabled.", ephemeral=True)
        if str(member.id) == str(ticket["creator_id"]):
            return await interaction.response.send_message(
                "The ticket creator is already in this ticket.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.cog._close_locks.setdefault(channel.id,asyncio.Lock()):
            ticket=await self.cog._get_ticket_from_channel(guild,channel.id)
            if not ticket or ticket['status']!=STATUS_OPEN:
                return await interaction.followup.send('The ticket changed or closed; no access was changed.',ephemeral=True)
            cfg=await load_config(self.cog.db,str(guild.id))
            if not can_manage_specific_ticket(user,cfg,ticket) or is_manager_only_ticket(ticket) or ticket['ticket_type']==TICKET_TYPE_STAFF_REPORT or str(member.id)==str(ticket['creator_id']):
                return await interaction.followup.send('The ticket or your permissions changed; no access was changed.',ephemeral=True)
            pending=await self.cog.db.fetchone("SELECT state FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=? AND state!='ready'",(ticket['id'],str(guild.id)))
            if pending:return await interaction.followup.send('A permission refresh needs manager review before changing access.',ephemeral=True)
            staff_roles = cfg['roles']['staff_team_role_ids'] + cfg['roles']['high_staff_role_ids'] + [str(r.id) for r in manager_plus_roles(guild, cfg)] + cfg['roles']['ticket_manager_role_ids'] + cfg['roles']['ticket_close_role_ids']
            winner_high = ticket['ticket_type'] == TICKET_TYPE_WINNER and is_winner_high_staff(member, cfg)
            winner_host = await self.cog.winner_ticket_host(channel.id) if ticket['ticket_type']==TICKET_TYPE_WINNER else None
            is_staff_target=member_has_any_role(member,staff_roles)
            if ticket['ticket_type'] == TICKET_TYPE_WINNER:
                read_only=bool(is_staff_target and not winner_high and str(member.id)!=str(winner_host))
            else:
                read_only=bool(ticket['staff_id'] and str(member.id)!=str(ticket['staff_id']) and is_staff_target)
            try:
                await channel.set_permissions(member,view_channel=True,send_messages=not read_only,add_reactions=True,read_message_history=True)
            except discord.HTTPException as exc:
                return await interaction.followup.send(f"❌ Could not add member: {exc}",ephemeral=True)
        await interaction.followup.send(f"✅ Added {member.mention} to ticket #{ticket['id']}.",ephemeral=True)

    @app_commands.command(name="remove", description="Remove a member from this ticket")
    @app_commands.describe(member="The member to remove")
    async def remove_member(self, interaction: discord.Interaction, member: discord.Member):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)
        if not can_manage_specific_ticket(user, cfg, ticket):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage this ticket.", ephemeral=True
            )
        if ticket['status']!=STATUS_OPEN:return await interaction.response.send_message('Only open tickets can have access changed.',ephemeral=True)
        if ticket["ticket_type"] == TICKET_TYPE_STAFF_REPORT or is_manager_only_ticket(ticket):
            return await interaction.response.send_message("Changing access to confidential or manager-only tickets is disabled.", ephemeral=True)
        if str(member.id) == str(ticket["creator_id"]):
            return await interaction.response.send_message("You cannot remove the ticket creator.", ephemeral=True)
        if self.cog.bot.user and member.id==self.cog.bot.user.id:
            return await interaction.response.send_message('You cannot remove the bot from its ticket.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.cog._close_locks.setdefault(channel.id,asyncio.Lock()):
            ticket=await self.cog._get_ticket_from_channel(guild,channel.id)
            if not ticket or ticket['status']!=STATUS_OPEN:
                return await interaction.followup.send('The ticket changed or closed; no access was changed.',ephemeral=True)
            cfg=await load_config(self.cog.db,str(guild.id))
            if not can_manage_specific_ticket(user,cfg,ticket) or is_manager_only_ticket(ticket) or ticket['ticket_type']==TICKET_TYPE_STAFF_REPORT or str(member.id)==str(ticket['creator_id']):
                return await interaction.followup.send('The ticket or your permissions changed; no access was changed.',ephemeral=True)
            if ticket['ticket_type']==TICKET_TYPE_WINNER and str(member.id)==str(await self.cog.winner_ticket_host(channel.id)):
                return await interaction.followup.send('You cannot remove the giveaway host from a winner ticket.',ephemeral=True)
            pending=await self.cog.db.fetchone("SELECT state FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=? AND state!='ready'",(ticket['id'],str(guild.id)))
            if pending:return await interaction.followup.send('A permission refresh needs manager review before changing access.',ephemeral=True)
            try:
                await channel.set_permissions(member,view_channel=False)
            except discord.HTTPException as exc:
                return await interaction.followup.send(f"❌ Could not remove member: {exc}",ephemeral=True)
        await interaction.followup.send(f"✅ Removed {member.mention} from ticket #{ticket['id']}.",ephemeral=True)

    @app_commands.command(name="rename", description="Rename this ticket channel")
    @app_commands.describe(name="New channel name")
    async def rename_ticket(self, interaction: discord.Interaction, name: str):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)
        if not can_manage_specific_ticket(user, cfg, ticket):
            return await interaction.response.send_message(
                "❌ You do not have permission to manage this ticket.", ephemeral=True
            )
        if ticket_value(ticket,'is_test',0) and not name.lower().startswith('test-'):
            name = 'test-' + name
        new_name = await unique_channel_name(guild, sanitize_channel_name(name, "ticket"))
        try:
            await channel.edit(name=new_name, reason=f"Ticket #{ticket['id']} renamed by {user}")
        except discord.HTTPException as exc:
            return await interaction.response.send_message(
                f"❌ Could not rename channel: {exc}", ephemeral=True
            )
        await interaction.response.send_message(
            f"✅ Ticket #{ticket['id']} renamed to `{new_name}`.", ephemeral=True
        )

    @app_commands.command(name="claim", description="Claim this ticket (assign yourself to it)")
    @app_commands.describe(reason="Optional reason for claiming")
    async def claim_ticket(self, interaction: discord.Interaction, reason: Optional[str] = None):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)
        if is_ticket_creator(ticket,user):
            return await interaction.response.send_message("You cannot claim a ticket you opened. Another authorised staff member must claim it.",ephemeral=True)
        winner_host = await self.cog.winner_ticket_host(channel.id) if ticket['ticket_type']==TICKET_TYPE_WINNER else None
        allowed = sensitive_manager(user,cfg) if is_manager_only_ticket(ticket) else ((is_winner_high_staff(user,cfg) or str(user.id)==str(winner_host)) if ticket['ticket_type']==TICKET_TYPE_WINNER else can_claim_ticket(user,cfg,ticket))
        if not allowed:
            return await interaction.response.send_message(
                "❌ Only authorised staff can claim support tickets; staff reports require Manager+.", ephemeral=True
            )
        if ticket["status"] != STATUS_OPEN:
            return await interaction.response.send_message("This ticket is closed.", ephemeral=True)
        if ticket["staff_id"]:
            return await interaction.response.send_message(
                f"This ticket is already claimed by staff member {ticket['staff_id']}.",
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.cog._close_locks.setdefault(channel.id, asyncio.Lock()):
            ticket = await self.cog._get_ticket_from_channel(guild, channel.id)
            if ticket is None or ticket["status"] != STATUS_OPEN or ticket["staff_id"]:
                return await interaction.followup.send("This ticket has already been claimed or closed.", ephemeral=True)
            if is_ticket_creator(ticket,user):
                return await interaction.followup.send("You cannot claim a ticket you opened. Another authorised staff member must claim it.",ephemeral=True)
            channel,error=await fresh_managed_channel(self.cog.db,guild,channel,ticket)
            if error:return await interaction.followup.send(error,ephemeral=True)
            if is_manager_only_ticket(ticket):
                changed=await self.cog.db.execute_changed("UPDATE tickets SET staff_id=?,claim_by=?,claim_at=?,claim_reason=?,claim_snapshot=NULL WHERE id=? AND status='open' AND staff_id IS NULL",(str(user.id),str(user.id),now_iso(),reason,ticket['id']))
                return await interaction.followup.send('Manager-only ticket claimed; channel access remains unchanged.' if changed else 'This ticket has already been claimed or closed.',ephemeral=True)
            if ticket['ticket_type']==TICKET_TYPE_WINNER:
                # Winner channels already enforce host/High Staff+ access.
                # Claiming must not remove those permissions or grant low staff write access.
                changed=await self.cog.db.execute_changed("UPDATE tickets SET staff_id=?,claim_by=?,claim_at=?,claim_reason=?,claim_snapshot=NULL WHERE id=? AND status='open' AND staff_id IS NULL",(str(user.id),str(user.id),now_iso(),reason,ticket['id']))
                if not changed: return await interaction.followup.send('This ticket has already been claimed or closed.',ephemeral=True)
                return await interaction.followup.send('Winner ticket claimed; its existing access rules are unchanged.',ephemeral=True)
            # Permission overwrites are evaluated by Discord; administrators bypass them.
            try:
                if not guild.chunked:
                    await guild.chunk(cache=True)
                if not guild.chunked:
                    return await interaction.followup.send('Cannot verify all staff members; claim not applied. Check the Server Members intent and bot permissions.',ephemeral=True)
                staff_ids = {str(r.id) for r in sensitive_manager_roles(guild, cfg)} if ticket['ticket_type'] == TICKET_TYPE_STAFF_REPORT else set(cfg['roles']['staff_team_role_ids'] + cfg['roles']['high_staff_role_ids'] + [str(r.id) for r in manager_plus_roles(guild, cfg)] + cfg['roles']['ticket_manager_role_ids'] + cfg['roles']['ticket_close_role_ids'])
                overwrites = dict(channel.overwrites)
                snapshot = {}
                def remember(target):
                    key = str(target.id)
                    if key not in snapshot:
                        old = overwrites.get(target)
                        snapshot[key] = {'view_channel': old.view_channel if old else None,
                                         'send_messages': old.send_messages if old else None,
                                         'read_message_history': old.read_message_history if old else None,
                                         'changed_history': False}
                for rid in staff_ids:
                    role = guild.get_role(int(rid))
                    if role is not None:
                        remember(role)
                        overwrite = overwrites.get(role, discord.PermissionOverwrite())
                        overwrite.view_channel, overwrite.send_messages = True, False
                        overwrites[role] = overwrite
                for member in guild.members:
                    if member.id in (user.id, int(ticket['creator_id']), self.cog.bot.user.id):
                        continue
                    if any(str(role.id) in staff_ids for role in member.roles):
                        remember(member)
                        overwrite = overwrites.get(member, discord.PermissionOverwrite())
                        overwrite.view_channel, overwrite.send_messages = True, False
                        overwrites[member] = overwrite
                remember(user)
                snapshot[str(user.id)]['changed_history'] = True
                overwrite = overwrites.get(user, discord.PermissionOverwrite())
                overwrite.view_channel, overwrite.send_messages, overwrite.read_message_history = True, True, True
                overwrites[user] = overwrite
                if len(overwrites) > 100:
                    return await interaction.followup.send('Cannot claim safely: more than 100 channel permission overwrites are needed. Ask an administrator to simplify staff roles.', ephemeral=True)
                changed = await self.cog.db.execute_changed(
                    "UPDATE tickets SET staff_id=?, claim_by=?, claim_at=?, claim_reason=?, claim_snapshot=? WHERE id=? AND status='open' AND staff_id IS NULL",
                    (str(user.id), str(user.id), now_iso(), reason, json.dumps(snapshot), int(ticket['id'])))
                if not changed:
                    return await interaction.followup.send('This ticket has already been claimed or closed.', ephemeral=True)
                try:
                    await channel.edit(overwrites=overwrites, reason=f"Ticket claimed by {user}")
                except discord.HTTPException:
                    await self.cog.db.execute("UPDATE tickets SET staff_id=NULL,claim_by=NULL,claim_at=NULL,claim_reason=NULL,claim_snapshot=NULL WHERE id=? AND staff_id=?", (ticket['id'],str(user.id)))
                    log.exception('Could not apply claim permissions')
                    return await interaction.followup.send('Could not claim: I could not update channel permissions. Check Manage Channels and Manage Roles.', ephemeral=True)
                try:
                    await channel.send(embed=discord.Embed(title=f"🙋 Ticket #{ticket['id']} claimed", description=f"Claimed by {user.mention}. Other staff can view but not send messages. Discord administrators bypass channel restrictions.", color=EMBED_BRAND_PURPLE))
                except discord.HTTPException:
                    log.exception('Ticket was claimed, but the announcement could not be posted')
                await interaction.followup.send('Ticket claimed; other staff are read-only (except Discord administrators).', ephemeral=True)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
                log.exception('Could not load staff members for claim')
                await interaction.followup.send('Could not check all staff members; claim not applied. Check the Server Members intent and bot permissions.', ephemeral=True)

    @app_commands.command(name="unclaim", description="Unclaim a ticket you claimed")
    async def unclaim_ticket(self, interaction: discord.Interaction):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message('Unknown member.', ephemeral=True)
        if str(ticket['staff_id']) != str(user.id) and not is_manager_plus(user, cfg):
            return await interaction.response.send_message('Only the claimant or Manager+ can unclaim this ticket.', ephemeral=True)
        if (ticket['ticket_type'] == TICKET_TYPE_STAFF_REPORT or is_manager_only_ticket(ticket)) and not sensitive_manager(user, cfg):
            return await interaction.response.send_message('Staff reports require Manager+.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.cog._close_locks.setdefault(channel.id, asyncio.Lock()):
            ticket = await self.cog._get_ticket_from_channel(guild, channel.id)
            if ticket is None or ticket['status'] != STATUS_OPEN or not ticket['staff_id']:
                return await interaction.followup.send('This ticket is not currently claimed.', ephemeral=True)
            if str(ticket['staff_id']) != str(user.id) and not is_manager_plus(user, cfg):
                return await interaction.followup.send('Only the claimant or Manager+ can unclaim this ticket.', ephemeral=True)
            channel,error=await fresh_managed_channel(self.cog.db,guild,channel,ticket)
            if error:return await interaction.followup.send(error,ephemeral=True)
            if ticket['ticket_type']==TICKET_TYPE_WINNER or is_manager_only_ticket(ticket):
                # The original auto-claim snapshot predates winner access rules;
                # restoring it would incorrectly grant ordinary staff write access.
                await self.cog.db.execute("UPDATE tickets SET staff_id=NULL,claim_by=NULL,claim_at=NULL,claim_reason=NULL,claim_snapshot=NULL WHERE id=?",(ticket['id'],))
                return await interaction.followup.send('Ticket unclaimed; its existing restricted access rules are unchanged.' if is_manager_only_ticket(ticket) else 'Winner ticket unclaimed; its existing access rules are unchanged.',ephemeral=True)
            if not ticket['claim_snapshot']:
                await self.cog.db.execute("UPDATE tickets SET staff_id=NULL,claim_by=NULL,claim_at=NULL,claim_reason=NULL WHERE id=?", (ticket['id'],))
                return await interaction.followup.send('Ticket unclaimed. It was claimed before this update, so original permissions were not recorded and could not be restored. Ask an administrator to review and fix its channel permissions before further use.', ephemeral=True)
            try:
                snapshot = json.loads(ticket['claim_snapshot'])
                overwrites = dict(channel.overwrites)
                for target, overwrite in list(overwrites.items()):
                    previous = snapshot.get(str(target.id))
                    if previous is None:
                        continue
                    # Preserve later manual changes where the field no longer matches the claim.
                    if overwrite.view_channel is True:
                        overwrite.view_channel = previous['view_channel']
                    expected_send = str(target.id) == str(ticket['staff_id'])
                    if overwrite.send_messages is expected_send:
                        overwrite.send_messages = previous['send_messages']
                    if previous['changed_history'] and overwrite.read_message_history is True:
                        overwrite.read_message_history = previous['read_message_history']
                    if overwrite.is_empty():
                        overwrites.pop(target)
                    else:
                        overwrites[target] = overwrite
                await channel.edit(overwrites=overwrites, reason=f'Ticket unclaimed by {user}')
            except (discord.HTTPException, ValueError, KeyError, TypeError):
                log.exception('Failed to restore permissions when unclaiming ticket %s', ticket['id'])
                return await interaction.followup.send('Could not safely restore the original permissions. The ticket remains claimed.', ephemeral=True)
            await self.cog.db.execute("UPDATE tickets SET staff_id=NULL,claim_by=NULL,claim_at=NULL,claim_reason=NULL,claim_snapshot=NULL WHERE id=?", (ticket['id'],))
            try:
                await channel.send('This ticket is no longer claimed.', allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.warning('Could not announce ticket unclaim %s', ticket['id'])
            await interaction.followup.send('Ticket unclaimed; original claim-related permissions restored where unchanged.', ephemeral=True)

    @app_commands.command(name="transcript", description="Generate and send a transcript of this ticket")
    async def ticket_transcript(self, interaction: discord.Interaction):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)
        if not (can_manage_specific_ticket(user, cfg, ticket) or is_ticket_creator(ticket, user)):
            return await interaction.response.send_message(
                "❌ You do not have permission to view this transcript.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        transcript, drive_file_id, dm_status = await self.cog.generate_transcript(ticket, channel, send_dm=cfg["tickets"].get("auto_transcript_dm", True))
        msg_id = await self.cog._upload_transcript_to_channel(guild, ticket, transcript)
        await self.cog.db.execute(
            "UPDATE tickets SET transcript_channel_id = ?, transcript_message_id = ?, transcript_drive_file_id = ? WHERE id = ?",
            (cfg["channels"].get("transcript_channel_id"), msg_id, drive_file_id, int(ticket["id"])),
        )
        await self.cog.bot.log_event(
            guild, "transcript_generated",
            f"Transcript for ticket #{ticket['id']} generated by {user.mention} "
            f"(drive file: {drive_file_id or '—'}).",
        )
        await self.cog.bot.storage.sync_database()
        await interaction.followup.send(
            embed=discord.Embed(
                title="📄 Transcript generated",
                description=f"Ticket **#{ticket['id']}** transcript saved locally and sent to the configured transcript channel when permitted "
                            f"(local file {drive_file_id or '—'}).",
                color=0x3498db,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="info", description="Show information about this ticket")
    async def ticket_info(self, interaction: discord.Interaction):
        ticket, guild, channel = await self.cog._ticket_or_error(interaction)
        if ticket is None:
            return
        cfg = await load_config(self.cog.db, str(guild.id))
        user = interaction.user
        if not isinstance(user, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)
        staff_authorized = can_manage_specific_ticket(user, cfg, ticket)
        if not (staff_authorized or is_ticket_creator(ticket, user)):
            return await interaction.response.send_message(
                "❌ You do not have permission to view this ticket.", ephemeral=True
            )
        creator_id = str(ticket["creator_id"])
        try:
            creator = guild.get_member(int(creator_id)) if creator_id.isascii() and creator_id.isdigit() else None
        except (TypeError, ValueError):
            creator = None
        claimant_id = str(ticket_value(ticket, "claim_by") or ticket_value(ticket, "staff_id") or "")
        try:
            staff = guild.get_member(int(claimant_id)) if claimant_id.isascii() and claimant_id.isdigit() else None
        except (TypeError, ValueError):
            staff = None
        embed = discord.Embed(
            title=f"Ticket #{ticket['id']} Information",
            description=f"Subject: {ticket['subject'] or '—'}",
            color=0x3498db,
        )
        embed.add_field(name="Type", value={TICKET_TYPE_GENERAL:"General Support",TICKET_TYPE_STAFF_REPORT:"Staff Report",TICKET_TYPE_WINNER:"Giveaway Winner"}.get(ticket["ticket_type"],"Ticket"), inline=True)
        embed.add_field(name="Status", value="Open" if ticket["status"] == STATUS_OPEN else "Closed", inline=True)
        embed.add_field(name="Created", value=ticket["created_at"], inline=False)
        embed.add_field(name="Creator", value=f"{creator.mention if creator else creator_id} ({creator_id})", inline=False)
        if ticket["closed_at"]:
            embed.add_field(name="Closed", value=str(ticket["closed_at"])[:100], inline=False)
            embed.add_field(name="Closed by", value=str(ticket["closed_by"] or "Unknown")[:100], inline=False)
        if claimant_id:
            embed.add_field(
                name="Claimed by",
                value=f"{staff.mention if staff else claimant_id} ({claimant_id})",
                inline=False,
            )
            if ticket_value(ticket, "claim_at"):
                embed.add_field(name="Claimed at", value=str(ticket_value(ticket, "claim_at"))[:100], inline=True)
            if staff_authorized and ticket_value(ticket, "claim_reason"):
                embed.add_field(name="Claim reason", value=discord.utils.escape_mentions(str(ticket_value(ticket, "claim_reason")))[:1024], inline=False)
        if ticket["transcript_dm_status"]:
            embed.add_field(name="Transcript DM", value=str(ticket["transcript_dm_status"])[:100], inline=True)
        archive_saved = bool(ticket_value(ticket, "transcript_drive_file_id"))
        archive_delivered = bool(ticket_value(ticket, "transcript_channel_id") and ticket_value(ticket, "transcript_message_id"))
        embed.add_field(
            name="Transcript archive",
            value="Saved locally" + (" and delivered" if archive_delivered else "") if archive_saved else "Not recorded",
            inline=True,
        )
        await interaction.response.send_message(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )


# --------------------------------------------------------------------------- #
# Cog
# --------------------------------------------------------------------------- #
class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db: Database = bot.db
        self._close_locks = {}
        self._category_locks = {}
        self._close_task = None
        self._legacy_controls_task = None
        self._next_loa_reminders = 0
        self._restore_tasks = set()
        self._restore_by_channel = {}

    async def cog_load(self):
        self._close_task = asyncio.create_task(self._close_request_loop())
        self._legacy_controls_task = asyncio.create_task(self._remove_old_unclaim_buttons())

    async def cog_unload(self):
        for task in list(self._restore_tasks):
            task.cancel()
        if self._restore_tasks:
            await asyncio.gather(*self._restore_tasks, return_exceptions=True)
        if self._legacy_controls_task:
            self._legacy_controls_task.cancel()
            try:
                await self._legacy_controls_task
            except asyncio.CancelledError:
                pass
        if self._close_task:
            self._close_task.cancel()
            try:
                await self._close_task
            except asyncio.CancelledError:
                pass

    def start_history_restore(self, guild, channel_id, ticket_id):
        key = (int(guild.id), int(channel_id))
        existing = self._restore_by_channel.get(key)
        if existing and not existing.done():
            return existing
        async def run():
            try:
                result = await restore_history(self, guild, channel_id, ticket_id)
            except FileNotFoundError:
                result = 'No saved local transcript was found. Original messages cannot be recovered without a transcript.'
            except (RuntimeError, ValueError) as exc:
                result = f'Restoration paused: {exc}'
            except Exception:
                log.exception('Transcript restoration failed for ticket %s', ticket_id)
                result = 'Restoration paused. Check bot permissions and the console; use /ticket restore-history to resume safely.'
            try:
                channel = await guild.fetch_channel(int(channel_id))
                await channel.send(result, allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                log.warning('Could not post restoration result for ticket %s', ticket_id)
        task = asyncio.create_task(run())
        self._restore_tasks.add(task)
        self._restore_by_channel[key] = task
        def finished(done):
            self._restore_tasks.discard(done)
            if self._restore_by_channel.get(key) is done:
                self._restore_by_channel.pop(key, None)
        task.add_done_callback(finished)
        return task

    async def _remove_old_unclaim_buttons(self):
        """Best-effort migration for previously posted bot ticket controls."""
        await self.bot.wait_until_ready()
        rows = await self.db.fetchall("SELECT guild_id,channel_id FROM tickets")
        allowed = {'ticket:request-close','ticket:claim','ticket:unclaim','ticket:close'}
        closed_allowed = {'ticket:reopen','ticket:delete','ticket:send-transcript'}
        for row in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            guild = self.bot.get_guild(int(row['guild_id']))
            channel = guild.get_channel(int(row['channel_id'])) if guild else None
            if channel is None: continue
            try:
                async for message in channel.history(limit=None,oldest_first=True):
                    if message.author.id != self.bot.user.id: continue
                    ids = {getattr(item,'custom_id',None) for component in message.components for item in getattr(component,'children',[])}
                    if 'ticket:unclaim' in ids and ids <= allowed:
                        await message.edit(view=OpenTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
                    elif {'ticket:send-transcript','ticket:reopen','ticket:delete'} <= ids and ids <= closed_allowed:
                        await message.edit(view=ClosedTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.warning('Could not migrate old ticket buttons in channel %s',row['channel_id'])
            await asyncio.sleep(0.2)

    async def _close_request_loop(self):
        while True:
            try:
                await asyncio.sleep(30)
                if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): continue
                await self.close_due_tickets()
                await self.restore_close_request_buttons()
                await self.remind_inactive_tickets()
                loop=asyncio.get_running_loop()
                if loop.time() >= self._next_loa_reminders:
                    self._next_loa_reminders=loop.time()+3600
                    loa=self.bot.tree.get_command('loa')
                    if loa is not None: await loa.send_end_reminders()
            except asyncio.CancelledError:
                return
            except Exception:
                log.exception('Automatic close worker failed')

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.guild is None or message.author.bot:
            return
        stamp = int(message.created_at.timestamp())
        await self.db.execute_changed("UPDATE tickets SET last_activity_at=?, inactivity_reminded_at=NULL WHERE guild_id=? AND channel_id=? AND status='open' AND (last_activity_at IS NULL OR last_activity_at<?)", (stamp,str(message.guild.id),str(message.channel.id),stamp))

    async def remind_inactive_tickets(self):
        cutoff = now_epoch() - 24*60*60
        rows = await self.db.fetchall("SELECT * FROM tickets WHERE status='open' AND is_test=0 AND last_activity_at<=? AND inactivity_reminded_at IS NULL", (cutoff,))
        for ticket in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            guild = self.bot.get_guild(int(ticket['guild_id']))
            channel = guild.get_channel(int(ticket['channel_id'])) if guild else None
            if channel is None: continue
            try:
                # Reconcile messages missed while the bot was offline. If history
                # cannot be read, skip rather than send a potentially false reminder.
                latest = None
                async for message in channel.history(limit=100):
                    if not message.author.bot:
                        latest = int(message.created_at.timestamp()); break
                if latest and latest > ticket['last_activity_at']:
                    await self.db.execute_changed("UPDATE tickets SET last_activity_at=?,inactivity_reminded_at=NULL WHERE id=? AND status='open' AND last_activity_at<?",(latest,ticket['id'],latest))
                    if latest > cutoff: continue
                current = await self.db.fetchone("SELECT * FROM tickets WHERE id=? AND status='open'",(ticket['id'],))
                if not current or current['last_activity_at'] > cutoff or current['inactivity_reminded_at'] is not None: continue
                stamp=now_epoch()
                claimed = await self.db.execute_changed("UPDATE tickets SET inactivity_reminded_at=? WHERE id=? AND status='open' AND inactivity_reminded_at IS NULL AND last_activity_at=?",(stamp,ticket['id'],current['last_activity_at']))
                if not claimed: continue
                try:
                    if is_manager_only_ticket(current):
                        await channel.send('This manager-only ticket has been inactive for at least 24 hours. Managers can review it.',allowed_mentions=discord.AllowedMentions.none())
                    else:
                        creator=discord.Object(id=int(ticket['creator_id']))
                        await channel.send(f"<@{ticket['creator_id']}> This ticket has been inactive for at least 24 hours. Please reply if you still need help.", allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[creator],replied_user=False))
                except discord.HTTPException:
                    await self.db.execute_changed("UPDATE tickets SET inactivity_reminded_at=NULL WHERE id=? AND inactivity_reminded_at=?",(ticket['id'],stamp))
                    log.warning('Could not send inactivity reminder for ticket %s',ticket['id'])
            except discord.HTTPException:
                log.warning('Could not inspect history for inactive ticket %s',ticket['id'])

    async def restore_close_request_buttons(self):
        """Add a button to active legacy requests, retrying if Discord is unavailable."""
        if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): return 0
        rows=await self.db.fetchall("SELECT * FROM tickets WHERE status='open' AND is_test=0 AND close_due_at IS NOT NULL AND close_due_at>? AND (close_request_message_id IS NULL OR close_request_message_id='')", (now_epoch(),))
        restored=0
        for ticket in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            guild=self.bot.get_guild(int(ticket['guild_id']))
            channel=guild.get_channel(int(ticket['channel_id'])) if guild else None
            if channel is None: continue
            async with self._close_locks.setdefault(channel.id,asyncio.Lock()):
                current=await self.db.fetchone("SELECT * FROM tickets WHERE id=? AND status='open' AND close_due_at=? AND close_due_at>? AND (close_request_message_id IS NULL OR close_request_message_id='')", (ticket['id'],ticket['close_due_at'],now_epoch()))
                if not current: continue
                if not current['close_requested_by'] or str(current['close_requested_by']) == str(current['creator_id']):
                    await self.db.execute_changed("UPDATE tickets SET close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL WHERE id=? AND status='open' AND close_due_at=? AND (close_requested_by=creator_id OR close_requested_by IS NULL OR close_requested_by='')",(current['id'],current['close_due_at']))
                    continue
                try:
                    message=await channel.send(f"<@{current['creator_id']}> A close request is active for this ticket. Press **Close my ticket** below to close it now, or it will close automatically <t:{int(current['close_due_at'])}:R>.", view=CloseRequestView(self.bot), allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=int(current['creator_id']))], replied_user=False))
                except discord.HTTPException:
                    log.warning('Could not add close button to pending ticket %s',current['id']);continue
                await self.db.execute("UPDATE tickets SET close_request_message_id=? WHERE id=? AND status='open' AND close_due_at=?", (str(message.id),current['id'],current['close_due_at']))
                restored+=1
        if restored: log.info('Added member close buttons to %d pending close request(s).',restored)
        return restored

    async def close_due_tickets(self):
        # Cancel legacy self-requests and requests with no verifiable requester.
        await self.db.execute_changed("UPDATE tickets SET close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL WHERE status='open' AND close_due_at IS NOT NULL AND (close_requested_by=creator_id OR close_requested_by IS NULL OR close_requested_by='')")
        rows = await self.db.fetchall("SELECT * FROM tickets WHERE status='open' AND close_due_at IS NOT NULL AND close_due_at<=?", (now_epoch(),))
        for ticket in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            guild = self.bot.get_guild(int(ticket['guild_id']))
            if guild is None or guild.me is None:
                continue
            channel = guild.get_channel(int(ticket['channel_id']))
            if channel is None:
                log.warning('Cannot auto-close ticket %s: channel unavailable', ticket['id'])
                continue
            try:
                await self.close_ticket(guild, channel, guild.me, 'Automatically closed 24 hours after request', expected_due=ticket['close_due_at'], require_due_reached=True)
            except Exception:
                log.exception('Automatic close failed for ticket %s; will retry', ticket['id'])

    @app_commands.command(name="staffstats", description="See a staff member's ticket and giveaway activity")
    @app_commands.describe(member="Staff member to inspect; defaults to you")
    async def staffstats(self, interaction: discord.Interaction, member: Optional[discord.Member] = None):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("This command is for server members.", ephemeral=True)
        cfg = await load_config(self.db, str(guild.id))
        if not is_manager_plus(interaction.user, cfg):
            return await interaction.response.send_message("Only Manager+ and administrators can view staff activity.", ephemeral=True)
        member = member or interaction.user
        gid, uid = str(guild.id), str(member.id)
        rows = await self.db.staff_activity(gid, str(self.bot.user.id))
        activity = next((r for r in rows if r['user_id'] == uid), None) or {'total_tickets': 0, 'total_giveaways': 0}
        embed = discord.Embed(title=f"Staff activity · {member.display_name}", color=0x5865f2,
            description="All-time totals use the same counts and adjustments as /staff lb total.")
        embed.add_field(name='Tickets closed', value=str(activity['total_tickets']), inline=True)
        embed.add_field(name='Giveaways hosted', value=str(activity['total_giveaways']), inline=True)
        embed.add_field(name='Combined total', value=str(activity['total_tickets'] + activity['total_giveaways']), inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name='staffstatsme', description='Privately view your own staff activity')
    async def staffstatsme(self, interaction: discord.Interaction):
        guild=interaction.guild
        if guild is None or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        cfg=await load_config(self.db,str(guild.id))
        role_ids=set(cfg['roles']['staff_team_role_ids']+cfg['roles']['high_staff_role_ids']+cfg['roles']['manager_role_ids'])-{str(guild.id)}
        if not member_has_any_role(interaction.user,role_ids) and not is_owner_or_admin(guild,interaction.user):
            return await interaction.response.send_message('Only configured staff can view their own stats.',ephemeral=True)
        rows=await self.db.staff_activity(str(guild.id),str(self.bot.user.id))
        row=next((r for r in rows if r['user_id']==str(interaction.user.id)),None) or {'total_tickets':0,'total_giveaways':0}
        embed=discord.Embed(title='Your staff activity',description='All-time totals use the same counts and adjustments as /staffstats.',color=0x5865f2)
        embed.add_field(name='Tickets closed',value=str(row['total_tickets']),inline=True)
        embed.add_field(name='Giveaways hosted',value=str(row['total_giveaways']),inline=True)
        embed.add_field(name='Combined total',value=str(row['total_tickets']+row['total_giveaways']),inline=True)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------------ #
    # Panel management
    # ------------------------------------------------------------------ #
    async def refresh_panels(self, guild_id: Optional[int] = None) -> None:
        guilds = []
        if guild_id:
            guilds = [self.bot.get_guild(guild_id)]
        else:
            guilds = list(self.bot.guilds)
        for guild in guilds:
            if guild is None:
                continue
            await self._refresh_panel_for_guild(guild, TICKET_TYPE_GENERAL)
            await self._refresh_panel_for_guild(guild, TICKET_TYPE_STAFF_REPORT)

    @staticmethod
    def make_panel_embed(ticket_type: str) -> discord.Embed:
        general = ticket_type == TICKET_TYPE_GENERAL
        embed = discord.Embed(
            title="🎫 General Support" if general else "📋 Staff Reports",
            description=("Click below to open a support ticket." if general else
                         "Click below to open a staff report. Server administrators can always view channels."),
            color=0x3498db if general else 0x9b59b6,
        )
        embed.set_footer(text="Bot configuration: /config dashboard")
        return embed

    async def _refresh_panel_for_guild(self, guild: discord.Guild, ticket_type: str) -> None:
        cfg = await load_config(self.db, str(guild.id))
        channels = cfg["channels"]
        key = "general_panel_channel_id" if ticket_type == TICKET_TYPE_GENERAL else "staff_panel_channel_id"
        msg_key = "panel_message_general" if ticket_type == TICKET_TYPE_GENERAL else "panel_message_staff"
        channel_id = channels.get(key)
        if not channel_id:
            return
        try:
            channel = guild.get_channel(int(channel_id)) or await guild.fetch_channel(int(channel_id))
        except (discord.HTTPException, ValueError):
            return

        embed = self.make_panel_embed(ticket_type)
        view = PanelView(ticket_type, self.bot)

        message_id = cfg["tickets"].get(msg_key)
        if message_id:
            try:
                message = await channel.fetch_message(int(message_id))
                await message.edit(embed=embed, view=view)
                return
            except discord.HTTPException:
                pass
        try:
            message = await channel.send(embed=embed, view=view)
            cfg["tickets"][msg_key] = str(message.id)
            await save_config(self.db, str(guild.id), cfg)
            await self.bot.storage.sync_database()
        except (discord.HTTPException, discord.Forbidden) as exc:
            log.warning("Could not post panel in %s: %s", channel.name, exc)

    # ------------------------------------------------------------------ #
    # Opening a ticket (from panel modal)
    # ------------------------------------------------------------------ #
    async def handle_ticket_open(
        self, interaction: discord.Interaction, ticket_type: str, subject: str, description: str
    ) -> None:
        guild = interaction.guild
        user = interaction.user
        if guild is None or not isinstance(user, discord.Member):
            return await interaction.response.send_message(
                "This panel only works inside a Discord server.", ephemeral=True
            )
        cfg = await load_config(self.db, str(guild.id))
        roles = cfg["roles"]

        # 1. Ticket blacklist
        bl = await self.db.fetchone(
            "SELECT 1 FROM ticket_blacklist WHERE guild_id = ? AND user_id = ?",
            (str(guild.id), str(user.id)),
        )
        if bl or await blocked_by_role(self.db, str(guild.id), "ticket", user):
            return await interaction.response.send_message(
                "You are blacklisted from this action.",
                ephemeral=True,
            )

        # 2. Limit check
        max_tickets = int(cfg["tickets"].get("max_tickets_per_user", 1))
        count = await self.db.fetchone(
            "SELECT COUNT(*) AS c FROM tickets WHERE guild_id = ? AND creator_id = ? AND status = ? AND is_test=0",
            (str(guild.id), str(user.id), STATUS_OPEN),
        )
        if count["c"] >= max_tickets:
            return await interaction.response.send_message(
                f"⚠️ You already have the maximum of **{max_tickets}** open ticket(s). "
                "Close an existing ticket before opening a new one.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self._category_locks.setdefault(guild.id, asyncio.Lock()):
            cfg = await load_config(self.db, str(guild.id))
            roles = cfg['roles']
            # 3. Category
            if ticket_type == TICKET_TYPE_GENERAL:
                cat_key, cat_name = "general_ticket_category_id", "General Support Tickets"
            else:
                cat_key, cat_name = "staff_report_category_id", "Staff Reports"
            category = None
            category_id = cfg["channels"].get(cat_key)
            if category_id:
                cat = guild.get_channel(int(category_id))
                if isinstance(cat, discord.CategoryChannel):
                    category = cat
            if category is not None and ticket_type == TICKET_TYPE_GENERAL and str(category.id) == str(cfg['channels'].get('winner_ticket_category_id')):
                return await interaction.followup.send('Support and giveaway winner categories must be separate. Set distinct categories in /config tickets and /config channels.', ephemeral=True)
            if category is None:
                try:
                    if ticket_type == TICKET_TYPE_STAFF_REPORT:
                        private = {guild.default_role: discord.PermissionOverwrite(view_channel=False)}
                        if guild.me:
                            private[guild.me] = discord.PermissionOverwrite(view_channel=True, manage_channels=True)
                        for rid in [str(r.id) for r in manager_plus_roles(guild, cfg)]:
                            role = guild.get_role(int(rid))
                            if role:
                                private[role] = discord.PermissionOverwrite(view_channel=True)
                        category = await guild.create_category(cat_name, overwrites=private)
                    else:
                        private = {guild.default_role: discord.PermissionOverwrite(view_channel=False)}
                        if guild.me:
                            private[guild.me] = discord.PermissionOverwrite(view_channel=True, manage_channels=True)
                        for rid in set(roles['staff_team_role_ids'] + roles['high_staff_role_ids'] + roles['ticket_manager_role_ids'] + [str(r.id) for r in manager_plus_roles(guild, cfg)]):
                            role = guild.get_role(int(rid))
                            if role:
                                private[role] = discord.PermissionOverwrite(view_channel=True)
                        category = await guild.create_category(cat_name, overwrites=private)
                except discord.HTTPException:
                    log.exception("Could not create ticket category")
                    return await interaction.followup.send("I could not create the ticket category. Give me Manage Channels, or set an existing category in /config tickets.", ephemeral=True)
                cfg["channels"][cat_key] = str(category.id)
                await save_config(self.db, str(guild.id), cfg)
            if ticket_type == TICKET_TYPE_GENERAL and str(category.id) == str(cfg['channels'].get('staff_report_category_id')):
                return await interaction.followup.send('The report and support categories must be different. Set a separate support category in /config tickets.', ephemeral=True)
            if ticket_type == TICKET_TYPE_STAFF_REPORT:
                if guild.me is None:
                    return await interaction.followup.send('Cannot verify report privacy: bot member is unavailable.', ephemeral=True)
                if str(category.id) == str(cfg['channels'].get('winner_ticket_category_id')):
                    return await interaction.followup.send('Staff report and giveaway winner categories must be separate. Update /config channels.', ephemeral=True)
                if str(category.id) == str(cfg['channels'].get('general_ticket_category_id')):
                    return await interaction.followup.send("The report and support categories must be different. Set a separate private report category in /config tickets.", ephemeral=True)
                if category.permissions_for(guild.default_role).view_channel:
                    return await interaction.followup.send("The report category is visible to everyone. Make it private to Manager+ before opening reports.", ephemeral=True)
                try:
                    if not guild.chunked:
                        await guild.chunk(cache=True)
                except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                    return await interaction.followup.send("Cannot verify report category privacy. Check the Server Members intent and try again.", ephemeral=True)
                if not guild.chunked:
                    return await interaction.followup.send("Cannot verify all server members for report privacy. Check the Server Members intent and try again.", ephemeral=True)

        test_settings = await self.db.fetchone('SELECT category_id FROM test_ticket_settings WHERE guild_id=?',(str(guild.id),))
        if test_settings and str(category.id)==test_settings['category_id']:
            return await interaction.followup.send('Live tickets cannot be created in the isolated test category. Choose a different live ticket category.',ephemeral=True)

        # 4. Ticket name
        name_base=ticket_channel_base_name(cfg,user,ticket_type)
        channel_name = await unique_channel_name(guild, name_base)

        # Copy the category snapshot first, then add only this opener and bot.
        # Individual access means this is not continuously Discord-synced.
        bot_member = guild.me
        if bot_member is None:
            return await interaction.followup.send("I cannot determine my server member. Check that the bot is in the server and restart it.", ephemeral=True)
        try:
            overwrites = category_ticket_overwrites(guild, category)
            category_baseline = category_overwrite_snapshot(overwrites)
        except ValueError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        # Recheck immediately after the last await and snapshot. Category
        # permissions could have changed while member/name lookups yielded.
        if ticket_type == TICKET_TYPE_STAFF_REPORT:
            manager_ids = {str(r.id) for r in manager_plus_roles(guild, cfg)}
            # A configured Staff/High Staff role is not made managerial solely
            # because its Discord position happens to sit above Manager.
            explicitly_lower = set(roles['staff_team_role_ids'] + roles['high_staff_role_ids']) - set(roles['manager_role_ids'])
            manager_ids -= explicitly_lower
            def report_manager(member):
                return is_owner_or_admin(guild, member) or member_has_any_role(member, manager_ids)
            for role in guild.roles:
                if (not role.permissions.administrator and str(role.id) not in manager_ids
                        and category.permissions_for(role).view_channel):
                    return await interaction.followup.send("The report category is visible to a non-manager role. Restrict its Discord category permissions to Manager+.", ephemeral=True)
            for target, permission in overwrites.items():
                if isinstance(target, discord.Role) or permission.view_channel is not True:
                    continue
                if target.id == guild.me.id:
                    continue
                member = guild.get_member(target.id)
                if member is None or not report_manager(member):
                    return await interaction.followup.send("The report category has a non-manager member access override. Restrict it to Manager+.", ephemeral=True)
            for member in guild.members:
                if member.id == guild.me.id or report_manager(member):
                    continue
                if category.permissions_for(member).view_channel:
                    return await interaction.followup.send("The report category is visible to a non-manager member. Restrict its Discord category permissions to Manager+.", ephemeral=True)
        grant_ticket_access(overwrites, user, view_channel=True, send_messages=True,
                            add_reactions=True, embed_links=True, attach_files=True, read_message_history=True)
        grant_ticket_access(overwrites, bot_member, view_channel=True, send_messages=True,
                            read_message_history=True, embed_links=True, attach_files=True)
        if len(overwrites) > 100:
            return await interaction.followup.send('The category has too many permission overwrites to add ticket access safely.', ephemeral=True)

        try:
            channel = await guild.create_text_channel(
                name=channel_name, category=category, overwrites=overwrites
            )
        except discord.HTTPException as exc:
            log.error("Failed to create ticket channel: %s", exc)
            return await interaction.followup.send(
                "❌ Could not create the ticket channel (bot may lack permissions).",
                ephemeral=True,
            )

        # Notification roles are configured per Discord category.
        ping_roles = await category_ping_roles(self.db, guild, category.id)
        pings = [role.mention for role in ping_roles]

        # 7. Insert into database
        ticket_id = await self.db.create_managed_ticket(
            guild.id,channel.id,ticket_type,user.id,category.id,subject[:100],category_baseline)

        embed = make_ticket_welcome(ticket_id,subject,description,user,ticket_type)

        await self.bot.log_event(
            guild, "ticket_created",
            f"Ticket **#{ticket_id}** ({'general' if ticket_type == TICKET_TYPE_GENERAL else 'staff report'}) "
            f"opened by {user.mention} ({user.id}) in {channel.mention}",
            fields=[("Ticket ID", str(ticket_id)), ("Creator", f"{user.name} ({user.id})")],
            actor_id=str(user.id), activity_kind='ticket', ticket_id=ticket_id,
        )

        try:
            await channel.send(content=" ".join(pings) if pings else None, embed=embed, view=OpenTicketView(self.bot), allowed_mentions=discord.AllowedMentions(everyone=False, roles=ping_roles, users=False, replied_user=False))
        except discord.HTTPException:
            log.exception("Ticket channel %s created, but welcome message failed", channel.id)
            return await interaction.followup.send(f"Ticket channel {channel.mention} was created, but I couldn't send the welcome message. Check my View Channel, Send Messages and Embed Links permissions.", ephemeral=True)

        await self.bot.storage.sync_database()

        await interaction.followup.send(
            f"✅ Your ticket was created: {channel.mention}\n"
            f"Ticket ID: **#{ticket_id}**",
            ephemeral=True,
        )

    # ------------------------------------------------------------------ #
    # Transcript helper (used by /close and /ticket transcript)
    # ------------------------------------------------------------------ #
    async def generate_transcript(
        self, ticket, channel: discord.TextChannel, *, send_dm: bool = True, closed_notice: bool = False
    ) -> tuple[str, Optional[str], str]:
        """Returns (transcript_text, drive_file_id, dm_status)."""
        messages = []
        async for m in channel.history(limit=None, oldest_first=True):
            messages.append(m)
        transcript = await build_transcript(ticket, channel, messages)
        drive_file_id = await self.bot.storage.store_transcript(int(ticket["id"]), transcript)

        dm_status = "not_attempted"
        if is_manager_only_ticket(ticket):
            return transcript, drive_file_id, "disabled for manager-only ticket"
        if not send_dm:
            return transcript, drive_file_id, "disabled"
        creator_id = ticket["creator_id"]
        try:
            member = channel.guild.get_member(int(creator_id))
            if member is None:
                try:
                    member = await channel.guild.fetch_member(int(creator_id))
                except discord.HTTPException:
                    member = None
            if member is None:
                dm_status = "failed"
            if member is not None:
                dm_status = "delivered"
                fh = io.BytesIO(transcript.encode("utf-8"))
                try:
                    await member.send(
                        embed=discord.Embed(title="🔒 Your ticket was closed" if closed_notice else "📄 Your ticket transcript", description=(f"Ticket **#{ticket['id']}** in **{channel.guild.name}** has been closed. Your transcript is attached." if closed_notice else f"Your transcript for ticket **#{ticket['id']}** in **{channel.guild.name}** is attached."), color=0x5865f2),
                        file=discord.File(fh, filename=f"ticket-{ticket['id']}-transcript.txt"),
                    )
                except (discord.Forbidden, discord.HTTPException) as exc:
                    dm_status = "failed"
                    log.warning("Transcript DM to %s failed: %s", creator_id, exc)
        except Exception as exc:  # noqa: BLE001
            dm_status = "failed"
            log.warning("Transcript DM lookup failed for %s: %s", creator_id, exc)
        return transcript, drive_file_id, dm_status

    async def _upload_transcript_to_channel(
        self, guild: discord.Guild, ticket, transcript: str, *, closer_id=None
    ) -> Optional[str]:
        cfg = await load_config(self.db, str(guild.id))
        # Never send a confidential report to a shared transcript channel.
        if ticket["ticket_type"] == TICKET_TYPE_STAFF_REPORT or is_manager_only_ticket(ticket) or ticket_value(ticket,'is_test',0):
            return None
        channel_id = cfg["channels"].get("transcript_channel_id")
        if not channel_id:
            return None
        try:
            tch = guild.get_channel(int(channel_id)) or await guild.fetch_channel(int(channel_id))
        except (discord.HTTPException, ValueError):
            return None
        try:
            fh = io.BytesIO(transcript.encode("utf-8"))
            mention=f' <@{int(closer_id)}>' if closer_id is not None and str(closer_id).isdigit() else ''
            msg = await tch.send(
                content=f"Transcript for ticket #{ticket['id']}:{mention}",
                file=discord.File(fh, filename=f"ticket-{ticket['id']}-transcript.txt"),
                allowed_mentions=discord.AllowedMentions.none(),
                silent=True,
            )
            return str(msg.id)
        except (discord.HTTPException, discord.Forbidden) as exc:
            log.warning("Transcript upload to %s failed: %s", channel_id, exc)
            return None

    # ------------------------------------------------------------------ #
    # Close flow
    # ------------------------------------------------------------------ #
    @app_commands.command(name="close", description="Close this ticket")
    async def handle_close(self, interaction: discord.Interaction, reason: Optional[str] = None) -> None:
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("Not in a guild.", ephemeral=True)
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await interaction.response.send_message(
                "This command must be used inside a ticket channel.", ephemeral=True
            )
        cfg = await load_config(self.db, str(guild.id))
        member = interaction.user
        if not isinstance(member, discord.Member):
            return await interaction.response.send_message("Unknown member.", ephemeral=True)

        ticket = await self.db.fetchone(
            "SELECT * FROM tickets WHERE guild_id = ? AND channel_id = ?",
            (str(guild.id), str(channel.id)),
        )
        if ticket is None:
            return await interaction.response.send_message(
                "This is not a ticket channel.", ephemeral=True
            )
        if ticket["status"] == STATUS_CLOSED:
            return await interaction.response.send_message(
                f"Ticket #{ticket['id']} is already closed.", ephemeral=True
            )
        if str(ticket['creator_id']) == str(member.id):
            return await interaction.response.send_message('You cannot close a ticket you opened. Ask another staff member to close it.', ephemeral=True)
        if not can_manage_specific_ticket(member, cfg, ticket, closing=True):
            return await interaction.response.send_message(
                "❌ You do not have permission to close this ticket.", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.close_ticket(guild, channel, member, reason)
        await interaction.followup.send(result, ephemeral=True)

    async def reopen_by_id(self,interaction,ticket_id):
        guild=interaction.guild
        if not guild or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        cfg=await load_config(self.db,str(guild.id))
        if not sensitive_manager(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ or Discord administrators can reopen by ID.',ephemeral=True)
        ticket=await self.db.fetchone('SELECT * FROM tickets WHERE guild_id=? AND id=?',(str(guild.id),int(ticket_id)))
        if not ticket:return await interaction.response.send_message('Ticket not found in this server.',ephemeral=True)
        if ticket['status']!=STATUS_CLOSED:return await interaction.response.send_message('This ticket is not closed.',ephemeral=True)
        old_id=int(ticket['channel_id']);channel=guild.get_channel(old_id)
        if channel is None:
            try:channel=await guild.fetch_channel(old_id)
            except discord.NotFound:channel=None
            except discord.HTTPException:
                return await interaction.response.send_message('Could not verify whether the old channel exists. No channel was created.',ephemeral=True)
        if channel is not None:
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id:
                return await interaction.response.send_message('The original channel is not a usable ticket channel; no replacement was created.',ephemeral=True)
            # Reuse the existing, guarded path and saved pre-close overwrites.
            from types import SimpleNamespace
            proxy=SimpleNamespace(guild=guild,channel=channel,user=interaction.user,response=interaction.response,followup=interaction.followup)
            return await self.reopen_ticket_interaction(proxy)
        if ticket_value(ticket,'is_test',0):
            return await interaction.response.send_message('The test channel was deleted; create a new test ticket instead. Test tickets are not recreated in live categories.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        category_id=cfg['channels'].get('reopen_ticket_category_id')
        category=guild.get_channel(int(category_id)) if category_id and str(category_id).isdigit() else None
        if not isinstance(category,discord.CategoryChannel) or category.guild.id!=guild.id:
            return await interaction.followup.send('Configure a private Manager-only reopened-ticket category in /config tickets first.',ephemeral=True)
        test_settings=await self.db.fetchone('SELECT category_id FROM test_ticket_settings WHERE guild_id=?',(str(guild.id),))
        if test_settings and str(category.id)==test_settings['category_id']:
            return await interaction.followup.send('Live tickets cannot be recreated in the isolated test category.',ephemeral=True)
        managers=sensitive_manager_roles(guild,cfg)
        if guild.me is None or not managers or any(role.id==guild.default_role.id for role in managers):
            return await interaction.followup.send('Cannot create a private ticket: configure a valid Manager role and check bot access.',ephemeral=True)
        if category.permissions_for(guild.default_role).view_channel:
            return await interaction.followup.send('The reopen category is visible to @everyone. Make it private to Manager+ before retrying.',ephemeral=True)
        manager_ids={r.id for r in managers}
        for target,overwrite in category.overwrites.items():
            if overwrite.view_channel is not True:continue
            if isinstance(target,discord.Role):
                if target.id not in manager_ids and not target.permissions.administrator:
                    return await interaction.followup.send('The reopen category grants a non-manager role access. Make the category Manager-only first.',ephemeral=True)
            elif isinstance(target,discord.Member):
                if target.id not in (guild.me.id,guild.owner_id) and not target.guild_permissions.administrator and not any(r.id in manager_ids for r in target.roles):
                    return await interaction.followup.send('The reopen category grants a non-manager member access. Make the category Manager-only first.',ephemeral=True)
            else:return await interaction.followup.send('Cannot verify category access safely; no channel was created.',ephemeral=True)
        overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,embed_links=True,attach_files=True)}
        for role in managers:overwrites[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
        if len(overwrites)>100:return await interaction.followup.send('Too many Manager role overwrites; no channel was created.',ephemeral=True)
        async with self._close_locks.setdefault(old_id,asyncio.Lock()):
            current=await self.db.fetchone('SELECT * FROM tickets WHERE guild_id=? AND id=?',(str(guild.id),ticket_id))
            if not current or current['status']!=STATUS_CLOSED or current['channel_id']!=str(old_id):
                return await interaction.followup.send('Ticket state changed; no replacement was created.',ephemeral=True)
            stage = 'preparing recovery'
            try:
                # Persist an unguessable marker before creating. If Discord
                # accepts a create but its response is lost, a retry finds it.
                job=await self.db.fetchone('SELECT * FROM ticket_recreate_jobs WHERE ticket_id=? AND guild_id=?',(ticket_id,str(guild.id)))
                if job and job['previous_channel_id']==str(old_id) and job['marker']:
                    marker=job['marker']
                else:
                    import secrets
                    marker=f'ticket-reopen:{ticket_id}:{secrets.token_hex(12)}'
                    tracked=await self.db.fetchone("SELECT 1 FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=? AND channel_id=? AND state='ready'",(ticket_id,str(guild.id),str(old_id)))
                    baseline=dump_category_snapshot(category_overwrite_snapshot(category_ticket_overwrites(guild,category))) if tracked else None
                    # Capture the parent before creating; recovering an earlier
                    # marker never invents a newer or broader baseline.
                    await self.db.execute("""INSERT INTO ticket_recreate_jobs(ticket_id,guild_id,previous_channel_id,state,marker,updated_at,category_snapshot,category_snapshot_category_id)
                        VALUES(?,?,?,'creating',?,?,?,?) ON CONFLICT(ticket_id) DO UPDATE SET guild_id=excluded.guild_id,previous_channel_id=excluded.previous_channel_id,
                        state='creating',channel_id=NULL,marker=excluded.marker,updated_at=excluded.updated_at,category_snapshot=excluded.category_snapshot,
                        category_snapshot_category_id=excluded.category_snapshot_category_id""",(ticket_id,str(guild.id),str(old_id),marker,now_iso(),baseline,str(category.id) if baseline else None))
                stage = 'checking recovery channels'
                channels=await find_marked_channels(guild,marker)
                if any(not isinstance(c,discord.TextChannel) for c in channels):
                    raise discord.InvalidData('Recovery marker found on a non-text channel')
                matches=channels
                if len(matches)>1:return await interaction.followup.send('Multiple matching recovery channels exist. An administrator must review them; no new channel was created.',ephemeral=True)
                if matches:
                    channel=matches[0]
                    stage = 'securing recovered channel'
                    await channel.edit(category=category,overwrites=overwrites,topic=marker,reason=f'Recover reopened ticket #{ticket_id}')
                else:
                    stage = 'creating replacement channel'
                    channel=await guild.create_text_channel(name=f'reopened-ticket-{ticket_id}',category=category,overwrites=overwrites,topic=marker,reason=f'Ticket #{ticket_id} reopened by {interaction.user}')
                stage = 'saving the replacement to the database'
                await self.db.finish_ticket_recreation(guild.id,ticket_id,old_id,channel.id,category.id,interaction.user.id)
            except (discord.HTTPException,ValueError,RuntimeError):
                log.exception('Could not safely recreate ticket %s during %s',ticket_id,stage)
                return await interaction.followup.send(f'Recreation was not confirmed while {stage}. If a channel was created, retry this command to recover it; check the console and permissions.',ephemeral=True)
            except Exception:
                log.exception('Ticket recreation/database failure %s during %s',ticket_id,stage)
                return await interaction.followup.send(f'Recreation was not confirmed while {stage}. Retry to recover any created channel, and check the console traceback.',ephemeral=True)
            try:
                await channel.send(embed=discord.Embed(title=f'Ticket #{ticket_id} reopened',description='The original channel was unavailable. This replacement is visible only to Manager+ and the bot; Discord administrators also bypass channel restrictions. Saved history will be reposted as labelled copies when available.',color=0x2ecc71),view=OpenTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.warning('Recreated ticket %s but could not post controls',ticket_id)
                controls=' Controls could not be posted; use /ticket controls after checking permissions.'
            else:controls=''
            try:await self.bot.log_event(guild,'ticket_reopened',f'Ticket #{ticket_id} recreated by <@{interaction.user.id}> in <#{channel.id}>.')
            except Exception:log.exception('Could not log recreated ticket %s',ticket_id)
        await interaction.followup.send(f'Ticket #{ticket_id} reopened in <#{channel.id}>. Only Manager+ and the bot can access it (Discord administrators bypass restrictions). Saved history will be restored as labelled copies when available.'+controls,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        if getattr(getattr(self.bot,'storage',None),'local_dir',None):
            self.start_history_restore(guild,channel.id,ticket_id)

    async def reopen_ticket_interaction(self,interaction):
        ticket,guild,channel=await self._ticket_or_error(interaction)
        if ticket is None: return
        cfg=await load_config(self.db,str(guild.id))
        if not isinstance(interaction.user,discord.Member) or not is_high_staff_plus(interaction.user,cfg):
            return await interaction.response.send_message('Only High Staff+ can reopen tickets.',ephemeral=True)
        if (ticket['ticket_type']==TICKET_TYPE_STAFF_REPORT or is_manager_only_ticket(ticket)) and not sensitive_manager(interaction.user,cfg):
            return await interaction.response.send_message('Staff reports and manager-only tickets can only be reopened by Manager+.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self._close_locks.setdefault(channel.id,asyncio.Lock()):
            ticket=await self._get_ticket_from_channel(guild,channel.id)
            if not ticket or ticket['status']!=STATUS_CLOSED: return await interaction.followup.send('This ticket is not closed.',ephemeral=True)
            snap=await self.db.fetchone('SELECT * FROM ticket_reopen_snapshots WHERE ticket_id=?',(ticket['id'],))
            if not snap: return await interaction.followup.send('This older ticket has no saved pre-close permissions, so it cannot be reopened safely. Open a new ticket instead.',ephemeral=True)
            archived_overwrites=dict(channel.overwrites)
            archived_name,archived_topic=channel.name,channel.topic
            try:
                if is_manager_only_ticket(ticket):
                    roles=sensitive_manager_roles(guild,cfg)
                    if guild.me is None or not roles or any(r.id==guild.default_role.id for r in roles):
                        raise ValueError('Manager-only permissions cannot be established safely.')
                    overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False),guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,embed_links=True,attach_files=True)}
                    for role in roles:overwrites[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
                    if len(overwrites)>100:raise ValueError('Too many manager roles.')
                else:
                    items=json.loads(snap['overwrites_json']);overwrites={}
                    for item in items:
                        target=guild.get_role(item['id']) if item['type']=='role' else guild.get_member(item['id'])
                        if target is None: raise ValueError('A saved role or member is no longer available.')
                        allow=discord.Permissions(item['allow']);deny=discord.Permissions(item['deny'])
                        overwrites[target]=discord.PermissionOverwrite.from_pair(allow,deny)
                    if guild.default_role not in overwrites or overwrites[guild.default_role].view_channel is not False: raise ValueError('Saved privacy settings are incomplete.')
                    if guild.me not in overwrites: raise ValueError('The bot is missing from the saved permissions.')
                if ticket['ticket_type']==TICKET_TYPE_STAFF_REPORT or is_manager_only_ticket(ticket):
                    if not guild.chunked:await guild.chunk(cache=True)
                    if not guild.chunked:raise ValueError('Cannot verify all guild members for sensitive-ticket privacy.')
                    creator=guild.owner_id if is_manager_only_ticket(ticket) else ticket['creator_id']
                    cfg=await load_config(self.db,str(guild.id))
                    if not private_report_map(guild,category_overwrite_snapshot(overwrites),creator_id=creator,manager_roles=sensitive_manager_roles(guild,cfg)):
                        raise ValueError('Saved permissions no longer satisfy the current sensitive-ticket privacy policy.')
                await channel.edit(name=snap['name'],topic=snap['topic'],overwrites=overwrites,reason=f"Ticket reopened by {interaction.user}")
            except (ValueError,KeyError,TypeError,discord.HTTPException,discord.ClientException,asyncio.TimeoutError) as exc:
                log.warning('Could not safely reopen ticket %s: %s',ticket['id'],exc)
                return await interaction.followup.send('Could not restore the saved permissions safely. Check that saved members and roles still exist and that I can manage the channel.',ephemeral=True)
            try:
                changed=await self.db.reopen_ticket_record(str(guild.id),ticket['id'],ticket['creator_id'],interaction.user.id)
                if not changed: raise RuntimeError('Ticket state changed during reopening')
            except Exception:
                log.exception('Database update failed while reopening ticket %s',ticket['id'])
                try:
                    await channel.edit(name=archived_name,topic=archived_topic,overwrites=archived_overwrites,reason='Rollback failed ticket reopening')
                    return await interaction.followup.send('Reopening failed; the closed channel permissions were restored.',ephemeral=True)
                except discord.HTTPException:
                    log.exception('Could not restore archive permissions after failed reopening of %s',ticket['id'])
                    return await interaction.followup.send('Reopening failed and I could not restore the closed permissions. An administrator must secure this channel immediately.',ephemeral=True)
            try:
                await channel.send(embed=discord.Embed(title=f"Ticket #{ticket['id']} reopened",description='This ticket has been reopened by authorised staff.',color=0x2ecc71),view=OpenTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException: log.warning('Could not post reopened ticket controls for %s',ticket['id'])
            if not ticket_value(ticket,'is_test',0):
                await self.bot.log_event(guild,'ticket_reopened',f"Ticket #{ticket['id']} reopened by <@{interaction.user.id}>.")
        await interaction.followup.send('Ticket reopened with Manager-only permissions.' if is_manager_only_ticket(ticket) else 'Ticket reopened with its saved pre-close permissions.',ephemeral=True)

    async def close_ticket(self, guild, channel, member, reason=None, *, expected_due=None, require_due_reached=False, expected_deadline_id=None):
        lock = self._close_locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            closure_started_at=now_epoch()
            ticket = await self._get_ticket_from_channel(guild, channel.id)
            if ticket is None or ticket['status'] != STATUS_OPEN:
                return 'This ticket is already closed or no longer exists.'
            channel,error=await fresh_managed_channel(self.db,guild,channel,ticket,for_close=True)
            if error:return error
            if expected_deadline_id is not None:
                deadline=await self.db.fetchone("""SELECT d.* FROM winner_ticket_deadlines d
                    JOIN winner_ticket_jobs j ON j.channel_id=d.channel_id AND j.winner_id=d.winner_id AND j.state='created'
                    JOIN giveaways g ON g.id=j.giveaway_id AND g.guild_id=d.guild_id
                    WHERE d.id=? AND d.guild_id=? AND d.ticket_id=? AND d.channel_id=? AND d.winner_id=?
                    AND d.state IN ('active','expired') AND d.closed_at IS NULL AND d.due_at<=?""",
                    (expected_deadline_id,str(guild.id),ticket['id'],str(channel.id),str(ticket['creator_id']),closure_started_at))
                if not deadline or ticket_value(ticket,'is_test',0) or is_manager_only_ticket(ticket) or ticket['ticket_type']!=TICKET_TYPE_WINNER:
                    return 'Winner deadline changed, was completed, or is no longer eligible; no automatic close performed.'
                # Durable before external transcript/archive work: a failure is
                # retryable and cannot turn a missed deadline into completion.
                await self.db.execute_changed("UPDATE winner_ticket_deadlines SET state='expired' WHERE id=? AND state='active'",(expected_deadline_id,))
            if expected_due is not None and (ticket['close_due_at'] != expected_due or (require_due_reached and (ticket['close_due_at'] is None or ticket['close_due_at'] > now_epoch()))):
                return 'Close request cancelled or rescheduled.'
            if expected_due is not None and (not ticket_value(ticket,'close_requested_by') or str(ticket['close_requested_by']) == str(ticket['creator_id'])):
                await self.db.execute_changed("UPDATE tickets SET close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL WHERE id=? AND status='open' AND close_due_at=? AND (close_requested_by=creator_id OR close_requested_by IS NULL OR close_requested_by='')",(ticket['id'],expected_due))
                return 'This close request was made by the opener or has no recorded requester and has been cancelled. Another authorised staff member must request closure.'
            cfg = await load_config(self.db, str(guild.id))
            # Save exact overwrites before archiving so a reopen preserves the
            # winner/claim privacy policy and explicit member permissions.
            snapshot=[]
            for target,overwrite in channel.overwrites.items():
                allow,deny=overwrite.pair()
                typ='role' if isinstance(target,discord.Role) or (isinstance(target,discord.Object) and target.type is discord.Role) else 'member'
                snapshot.append({'id':target.id,'type':typ,'allow':allow.value,'deny':deny.value})
            await self.db.execute('INSERT INTO ticket_reopen_snapshots(ticket_id,name,topic,overwrites_json) VALUES(?,?,?,?) ON CONFLICT(ticket_id) DO UPDATE SET name=excluded.name,topic=excluded.topic,overwrites_json=excluded.overwrites_json',(ticket['id'],channel.name,channel.topic,json.dumps(snapshot)))
            if ticket_value(ticket,'is_test',0):
                transcript, local_file, dm_status, transcript_msg_id = '', None, 'disabled for isolated test', None
            else:
                transcript, local_file, dm_status = await self.generate_transcript(ticket, channel, send_dm=True, closed_notice=True)
                closer_id=member.id if not getattr(member,'bot',False) else (ticket_value(ticket,'close_requested_by') if expected_due is not None else None)
                transcript_msg_id = await self._upload_transcript_to_channel(guild, ticket, transcript,closer_id=closer_id)
            overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False)}
            if guild.me is not None:
                overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, embed_links=True, attach_files=True)
            creator = guild.get_member(int(ticket['creator_id']))
            if creator and not is_manager_only_ticket(ticket):
                overwrites[creator] = discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True)
            managers = {str(r.id) for r in (sensitive_manager_roles(guild,cfg) if ticket['ticket_type'] in (TICKET_TYPE_STAFF_REPORT,TICKET_TYPE_WINNER) or is_manager_only_ticket(ticket) else manager_plus_roles(guild,cfg))}
            high = {str(r.id) for r in (winner_high_roles(guild,cfg) if ticket['ticket_type']==TICKET_TYPE_WINNER else high_staff_plus_roles(guild,cfg))}
            archive_roles = set(managers)
            if ticket['ticket_type'] != TICKET_TYPE_STAFF_REPORT and not is_manager_only_ticket(ticket):
                archive_roles.update(high | set(cfg['roles']['high_staff_role_ids'] + cfg['roles']['ticket_manager_role_ids'] + cfg['roles']['staff_team_role_ids'] + cfg['roles']['ticket_close_role_ids']))
            for rid in archive_roles:
                role = guild.get_role(int(rid)) if rid else None
                if role:
                    can_write = ticket['ticket_type'] != TICKET_TYPE_WINNER or rid in high or rid in managers or rid in cfg['roles']['high_staff_role_ids']
                    overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=can_write, read_message_history=True)
            if ticket['ticket_type'] == TICKET_TYPE_WINNER and not is_manager_only_ticket(ticket):
                host_id=await self.winner_ticket_host(channel.id)
                host=guild.get_member(int(host_id)) if host_id else None
                if host and str(host.id)!=str(ticket['creator_id']):
                    overwrites[host] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
            creator_name=creator.name if creator else None
            if creator_name is None and hasattr(self.bot, 'fetch_user'):
                try:
                    creator_name=(await self.bot.fetch_user(int(ticket['creator_id']))).name
                except discord.HTTPException:
                    pass
            test_label = 'test-' if ticket_value(ticket,'is_test',0) else ''
            archive_name=sanitize_channel_name(f"closed-{test_label}{creator_name or ticket['creator_id']}", "closed-ticket")
            archive_topic=f"[CLOSED] {ticket['subject'] or 'ticket'}"
            archive_plan=None
            if ticket['ticket_type']==TICKET_TYPE_WINNER and not ticket_value(ticket,'is_test',0) and not is_manager_only_ticket(ticket) and guild.me:
                active=await self.db.fetchone("SELECT * FROM winner_ticket_deadlines WHERE guild_id=? AND ticket_id=? AND state IN ('active','expired') AND closed_at IS NULL",(str(guild.id),ticket['id']))
                if active and (active['state']=='expired' or active['due_at']<=closure_started_at):
                    jobs=await self.db.fetchall("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                        WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(str(channel.id),str(ticket['creator_id']),str(guild.id)))
                    if len(jobs)==1 and jobs[0]['host_id'] and str(jobs[0]['host_id']).isdigit():
                        archive_plan={'category_id':str(channel.category_id) if channel.category_id else None,
                            'before_name':channel.name,'before_topic':channel.topic,'before_overwrites':category_overwrite_snapshot(channel.overwrites),
                            'after_name':archive_name,'after_topic':archive_topic,'after_overwrites':category_overwrite_snapshot(overwrites),'host_id':jobs[0]['host_id']}
            closed_at = now_iso()
            requester=ticket_value(ticket,'close_requested_by') if expected_due is not None else None
            credited_id=str(requester or member.id);actual_id=str(member.id)
            changed=await self.db.close_ticket_record(int(ticket['id']),str(guild.id),closure_started_at,(
                STATUS_CLOSED, closed_at, credited_id, None if ticket_value(ticket,'is_test',0) else cfg['channels'].get('transcript_channel_id'),
                transcript_msg_id, local_file, dm_status, actual_id),archive_plan=archive_plan)
            if not changed:
                return 'Ticket changed during closure; the deadline outcome was not changed.'
            if not ticket_value(ticket,'is_test',0):
                await self.bot.log_event(guild, 'ticket_closed',
                    f"Ticket #{ticket['id']} closure credited to <@{credited_id}>. Closed/confirmed by <@{actual_id}>. Reason: {reason or '—'}. Transcript DM: {dm_status}.",
                    fields=[('Opened by', f"<@{ticket['creator_id']}>")],
                    actor_id=credited_id, activity_kind='ticket', ticket_id=ticket['id'])
            if archive_plan:
                from core.winner_archive_service import WinnerArchive
                job=await self.db.fetchone("SELECT deadline_id FROM winner_deadline_archive_jobs WHERE guild_id=? AND ticket_id=? AND ticket_closed_at=?",(str(guild.id),ticket['id'],closed_at))
                try:outcome=await WinnerArchive(self.bot).resume(guild,job['deadline_id']) if job else 'not-ready'
                except Exception:
                    log.exception('Winner archive recovery failed for ticket %s',ticket['id']);outcome='unavailable'
                if outcome=='complete':return f"Ticket #{ticket['id']} closed. Transcript DM: {dm_status}."
                return f"Ticket #{ticket['id']} was closed, but archiving or posting controls is unconfirmed ({outcome}). Check channel permissions and deadline status."
            try:
                await channel.edit(name=archive_name, topic=archive_topic, overwrites=overwrites)
                closed_description = 'TEST ticket: staff can reopen or delete this channel. No automatic transcript is sent.' if test_label else 'Staff can reopen or delete this channel. Transcripts are handled automatically.'
                await channel.send(embed=discord.Embed(title=f"🔒 {'TEST ' if test_label else ''}Ticket #{ticket['id']} closed", description=closed_description, color=0x747f8d), view=ClosedTicketView(self.bot))
                await self.db.execute_changed("UPDATE winner_ticket_deadlines SET last_error=NULL WHERE guild_id=? AND ticket_id=? AND channel_id=? AND state='expired' AND closed_at=? AND last_error='Archive not yet confirmed'",(str(guild.id),ticket['id'],str(channel.id),closure_started_at))
            except discord.HTTPException:
                log.exception('Failed to archive ticket %s or post controls', ticket['id'])
                return f"Ticket #{ticket['id']} was closed, but archiving or posting controls failed. Transcript DM: {dm_status}. Check channel permissions."
            return f"Ticket #{ticket['id']} closed. Transcript DM: {dm_status}."

    # ------------------------------------------------------------------ #
    # Ticket helpers
    # ------------------------------------------------------------------ #
    async def winner_ticket_host(self,channel_id):
        row=await self.db.fetchone('SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id WHERE j.channel_id=?',(str(channel_id),))
        if row:return str(row['host_id'])
        test=await self.db.fetchone("SELECT host_id FROM test_ticket_metadata WHERE channel_id=?",(str(channel_id),))
        return str(test['host_id']) if test and test['host_id'] else None

    async def _get_ticket_from_channel(self, guild: discord.Guild, channel_id: int):
        return await self.db.fetchone(
            "SELECT * FROM tickets WHERE guild_id = ? AND channel_id = ?",
            (str(guild.id), str(channel_id)),
        )

    async def _ticket_or_error(self, interaction: discord.Interaction):
        guild = interaction.guild
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "This command must be used inside a ticket channel.", ephemeral=True
            )
            return None, guild, channel
        ticket = await self._get_ticket_from_channel(guild, channel.id)
        if ticket is None:
            await interaction.response.send_message(
                "This is not a ticket channel.", ephemeral=True
            )
            return None, guild, channel
        return ticket, guild, channel

    def _can_manage_ticket_blacklist(self, member: discord.Member, cfg: dict) -> bool:
        return is_high_staff_plus(member, cfg)


async def setup(bot):
    await bot.add_cog(Tickets(bot))
