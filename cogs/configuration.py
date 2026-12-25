"""Interactive configuration dashboard.

* /config opens a dashboard with 9 buttons.
* Each button opens a page of dropdowns (role/channel selectors, toggles,
  number selectors) plus modals for free-text settings.
* Every interaction re-checks server-side: only the configured Manager role,
  guild owner, or member with the real Administrator permission can change settings.
* Settings persist per-guild in the Google Drive-backed database.
"""
from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands, ui
from discord.ext import commands

from core.checks import can_manage_exact_config
from core.config_store import DEFAULT_CONFIG, load_config, reset_section, save_config
from core.database import Database
from core.interaction_errors import SafeView, SafeModal

log = logging.getLogger("config")
CONFIG_RESET_SECTIONS = frozenset({"all", "tickets", "giveaways", "roles", "channels", "logs", "blacklists"})


# --------------------------------------------------------------------------- #
# Page definitions
# --------------------------------------------------------------------------- #
PAGES: dict[str, list[dict]] = {
    "tickets": [
        {"section": "tickets", "key": "max_tickets_per_user", "label": "Max tickets per user", "kind": "int", "options": [1, 2, 3, 5, 10]},
        {"modal": "tickets", "section": "tickets", "key": "ticket_name_format", "label": "✏️ Ticket naming format", "modal_label": "Ticket naming format", "hint": "Placeholders: {user_id} {user_name}", "current_as": "text"},
        {"section": "channels", "key": "general_ticket_category_id", "label": "Support ticket category", "kind": "channel"},
        {"section": "channels", "key": "reopen_ticket_category_id", "label": "Manager-only reopened ticket category", "kind": "channel"},
        {"section": "channels", "key": "staff_report_category_id", "label": "Staff report category", "kind": "channel"},
        {"section": "channels", "key": "transcript_channel_id", "label": "Transcript channel (not reports)", "kind": "channel"},
        {"section": "channels", "key": "ticket_log_channel_id", "label": "Ticket closure log channel", "kind": "channel"},
        {"section": "channels", "key": "ticket_created_log_channel_id", "label": "Ticket creation log channel", "kind": "channel"},
        {"section": "roles", "key": "staff_team_role_ids", "label": "Staff Team roles", "kind": "roles"},
        {"section": "roles", "key": "high_staff_role_ids", "label": "High Staff roles", "kind": "roles"},
        {"section": "roles", "key": "manager_role_ids", "label": "Manager+ roles", "kind": "roles"},
        {"section": "roles", "key": "ticket_close_role_ids", "label": "Ticket closing roles", "kind": "roles"},
    ],
    "giveaways": [
        {"section": "giveaways", "key": "default_duration_seconds", "label": "Default duration (seconds)", "kind": "int", "options": [3600, 21600, 86400, 604800, 2592000]},
        {"section": "giveaways", "key": "default_winner_count", "label": "Default winner count", "kind": "int", "options": [1, 2, 3, 5, 10, 20]},
        {"section": "giveaways", "key": "auto_winner_tickets", "label": "Auto winner tickets on completion", "kind": "bool"},
        {"section": "giveaways", "key": "host_notify", "label": "Ping host on completion", "kind": "bool"},
        {"modal": "giveaways", "section": "giveaways", "key": "entry_requirement", "label": "✏️ Entry requirement (optional)", "modal_label": "Entry requirement", "hint": "Leave empty for no requirement"},
    ],
    "roles": [
        {"section": "roles", "key": "staff_team_role_ids", "label": "Staff Team", "kind": "roles"},
        {"section": "roles", "key": "high_staff_role_ids", "label": "High Staff", "kind": "roles"},
        {"section": "roles", "key": "manager_role_ids", "label": "Manager+", "kind": "roles"},
        {"section": "roles", "key": "ticket_manager_role_ids", "label": "Ticket Manager", "kind": "roles"},
        {"section": "roles", "key": "ticket_close_role_ids", "label": "Ticket Closing Staff", "kind": "roles"},
        {"section": "roles", "key": "giveaway_creator_role_ids", "label": "Giveaway Creator", "kind": "roles"},
        {"section": "roles", "key": "giveaway_manager_role_ids", "label": "Giveaway Manager", "kind": "roles"},
        {"section": "roles", "key": "giveaway_reroll_role_ids", "label": "Giveaway Reroll Manager", "kind": "roles"},
        {"section": "roles", "key": "giveaway_end_role_ids", "label": "Giveaway End Manager", "kind": "roles"},
    ],
    "channels": [
        {"section": "channels", "key": "general_panel_channel_id", "label": "General Support panel channel", "kind": "channel"},
        {"section": "channels", "key": "staff_panel_channel_id", "label": "Staff Report panel channel", "kind": "channel"},
        {"section": "channels", "key": "transcript_channel_id", "label": "Transcript channel", "kind": "channel"},
        {"section": "channels", "key": "ticket_log_channel_id", "label": "Ticket closure log channel", "kind": "channel"},
        {"section": "channels", "key": "ticket_created_log_channel_id", "label": "Ticket creation log channel", "kind": "channel"},
        {"section": "channels", "key": "giveaway_announcement_channel_id", "label": "Giveaway announcement channel", "kind": "channel"},
        {"section": "channels", "key": "giveaway_log_channel_id", "label": "Giveaway log channel", "kind": "channel"},
        {"section": "channels", "key": "winner_ticket_log_channel_id", "label": "Winner ticket log channel", "kind": "channel"},
        {"section": "channels", "key": "winner_ticket_category_id", "label": "Winner ticket category", "kind": "channel"},
        {"section": "channels", "key": "general_ticket_category_id", "label": "General ticket category", "kind": "channel"},
        {"section": "channels", "key": "staff_report_category_id", "label": "Staff report category", "kind": "channel"},
    ],
    "logs": [
        {"section": "channels", "key": "ticket_log_channel_id", "label": "Ticket closure log channel", "kind": "channel"},
        {"section": "channels", "key": "ticket_created_log_channel_id", "label": "Ticket creation log channel", "kind": "channel"},
        {"section": "channels", "key": "giveaway_log_channel_id", "label": "Giveaway log channel", "kind": "channel"},
        {"section": "channels", "key": "winner_ticket_log_channel_id", "label": "Winner ticket log channel", "kind": "channel"},
        {"section": "blacklists", "key": "log_channel_id", "label": "Blacklist log channel", "kind": "channel"},
        {"section": "logs", "key": "channel_id", "label": "Fallback log channel", "kind": "channel"},
    ] + [
        {"section": "logs", "key": "enabled", "label": f"Log {evt} ({label})", "kind": "logevent", "event": evt, "event_label": label}
        for evt, label in [
            ("ticket_created", "Ticket creation"),
            ("ticket_closed", "Ticket closure"),
            ("transcript_generated", "Transcript generation"),
            ("transcript_delivered", "Transcript delivery"),
            ("giveaway_created", "Giveaway creation"),
            ("giveaway_completed", "Giveaway completion"),
            ("giveaway_rerolled", "Giveaway rerolls"),
            ("winner_ticket_created", "Winner ticket creation"),
            ("blacklist_added", "Blacklist additions"),
            ("blacklist_removed", "Blacklist removals"),
            ("config_changed", "Configuration changes"),
            ("permission_changed", "Permission changes"),
        ]
    ],
    "permissions": [],
    "blacklist": [
        {"section": "blacklists", "key": "reason_mandatory", "label": "Reason mandatory", "kind": "bool"},
        {"section": "blacklists", "key": "log_actions", "label": "Log blacklist actions", "kind": "bool"},
        {"section": "blacklists", "key": "log_channel_id", "label": "Blacklist log channel", "kind": "channel"},
    ],
}

PAGE_TITLES = {
    "tickets": "🎫 Ticket Configuration",
    "giveaways": "🎁 Giveaway Configuration",
    "roles": "👥 Role Configuration",
    "channels": "💬 Channel Configuration",
    "logs": "📋 Logging Configuration",
    "permissions": "🔐 Permission Configuration",
    "blacklist": "🚫 Blacklist Configuration",
    "view": "👁️ Current Configuration",
    "reset": "🗑️ Reset Configuration",
}


def _valid_config_id(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text if text.isascii() and text.isdigit() and 1 <= len(text) <= 24 else None


def _bounded_display(items, *, limit=850) -> str:
    text = "\n".join(items) or "—"
    if len(text) <= limit:
        return text
    suffix = "\n… (additional entries omitted)"
    return text[:max(0, limit - len(suffix))].rstrip() + suffix


def build_config_view_embed(guild, cfg: dict) -> discord.Embed:
    """Render all user-configurable runtime settings without trusting stored IDs."""
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    channels = cfg.get("channels") if isinstance(cfg.get("channels"), dict) else {}
    tickets = cfg.get("tickets") if isinstance(cfg.get("tickets"), dict) else {}
    stafflist = cfg.get("stafflist") if isinstance(cfg.get("stafflist"), dict) else {}
    giveaways = cfg.get("giveaways") if isinstance(cfg.get("giveaways"), dict) else {}
    blacklists = cfg.get("blacklists") if isinstance(cfg.get("blacklists"), dict) else {}
    logs = cfg.get("logs") if isinstance(cfg.get("logs"), dict) else {}
    log_events = logs.get("enabled") if isinstance(logs.get("enabled"), dict) else {}

    def scalar(value, fallback="—", maximum=100):
        if value is None:
            return fallback
        if isinstance(value, (str, int, float, bool)):
            return str(value)[:maximum]
        return fallback

    def resolve_channel(value):
        if value is None or value == "":
            return "—"
        channel_id = _valid_config_id(value)
        if channel_id is None:
            return f"_invalid ({str(value)[:60]})_"
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            return f"_missing ({channel_id})_"
        return f"`{str(getattr(channel, 'name', 'channel'))[:80]}` ({channel_id})"

    def resolve_role(value):
        if value is None or value == "":
            return "—"
        role_id = _valid_config_id(value)
        if role_id is None:
            return f"_invalid ({str(value)[:60]})_"
        role = guild.get_role(int(role_id))
        if role is None:
            return f"_missing ({role_id})_"
        return f"`{str(getattr(role, 'name', 'role'))[:80]}` ({role_id})"

    def resolve_role_list(values):
        if not isinstance(values, (list, tuple)):
            return "_invalid role list_" if values else "—"
        parts = [resolve_role(value) for value in values[:8]]
        if len(values) > 8:
            parts.append(f"+{len(values) - 8} more")
        return _bounded_display(parts)

    def resolve_channel_list(values):
        if not isinstance(values, (list, tuple)):
            return "_invalid channel list_" if values else "—"
        parts = [resolve_channel(value) for value in values[:8]]
        if len(values) > 8:
            parts.append(f"+{len(values) - 8} more")
        return _bounded_display(parts)

    def add(name, value):
        embed.add_field(name=name[:256], value=_bounded_display([str(value)]), inline=False)

    embed = discord.Embed(
        title="👁️ Current Configuration",
        description=f"Guild: {str(getattr(guild, 'name', guild.id))[:200]}",
        color=0x5865f2,
    )
    add("🎫 Ticket settings", "\n".join((
        f"Max per user: {scalar(tickets.get('max_tickets_per_user'), '1')}",
        f"Name format: {scalar(tickets.get('ticket_name_format'), '{user_name}')}",
        f"Auto transcript: {scalar(tickets.get('auto_transcript'), 'True')} · DM: {scalar(tickets.get('auto_transcript_dm'), 'True')}",
        f"Delete on close: {scalar(tickets.get('delete_on_close'), 'False')}",
        f"Staff pings: team {scalar(tickets.get('ping_staff_team'), 'True')} · high staff {scalar(tickets.get('ping_high_staff'), 'True')} · report manager {scalar(tickets.get('ping_manager_on_report'), 'True')}",
        f"Panel questions: support {'customized' if tickets.get('panel_message_general') else 'default'} · staff report {'customized' if tickets.get('panel_message_staff') else 'default'}; edit with /ticket question-set/list/remove",
    )))
    add("🪪 Staff-list settings", f"Role-based list starting role: {resolve_role(stafflist.get('starting_role_id'))}\nUse /stafflist config to change this role.")
    add("🎁 Giveaway settings", "\n".join((
        f"Default duration: {scalar(giveaways.get('default_duration_seconds'), '86400')}s",
        f"Default winners: {scalar(giveaways.get('default_winner_count'), '1')}",
        f"Auto winner tickets: {scalar(giveaways.get('auto_winner_tickets'), 'True')}",
        f"Winner notify: {scalar(giveaways.get('winner_notify'), 'True')} · Host notify: {scalar(giveaways.get('host_notify'), 'True')}",
        f"Entry requirement: {scalar(giveaways.get('entry_requirement'), 'None', 250)}",
    )))
    add("👥 Roles", "\n".join((
        f"Staff Team: {resolve_role_list(roles.get('staff_team_role_ids'))}",
        f"High Staff: {resolve_role_list(roles.get('high_staff_role_ids'))}",
        f"Manager+: {resolve_role_list(roles.get('manager_role_ids'))}",
        f"Ticket Manager: {resolve_role_list(roles.get('ticket_manager_role_ids'))}",
        f"Ticket Closing: {resolve_role_list(roles.get('ticket_close_role_ids'))}",
        f"Staff report access: {resolve_role_list(roles.get('staff_report_access_role_ids'))}",
    )))
    add("🎁 Giveaway roles", "\n".join((
        f"Creators: {resolve_role_list(roles.get('giveaway_creator_role_ids'))}",
        f"Managers: {resolve_role_list(roles.get('giveaway_manager_role_ids'))}",
        f"Reroll: {resolve_role_list(roles.get('giveaway_reroll_role_ids'))}",
        f"End: {resolve_role_list(roles.get('giveaway_end_role_ids'))}",
    )))
    add("🚫 Blacklist settings", "\n".join((
        "Blacklist commands require High Staff+ / admin / owner / operator.",
        f"Reason mandatory: {scalar(blacklists.get('reason_mandatory'), 'True')}",
        f"Action logging: {scalar(blacklists.get('log_actions'), 'True')} · channel: {resolve_channel(blacklists.get('log_channel_id'))}",
    )))
    add("💬 Channels", "\n".join((
        f"General panel: {resolve_channel(channels.get('general_panel_channel_id'))}",
        f"Staff panel: {resolve_channel(channels.get('staff_panel_channel_id'))}",
        f"Transcript: {resolve_channel(channels.get('transcript_channel_id'))}",
        f"Ticket close log: {resolve_channel(channels.get('ticket_log_channel_id'))}",
        f"Ticket create log: {resolve_channel(channels.get('ticket_created_log_channel_id'))}",
        f"GW announcement: {resolve_channel(channels.get('giveaway_announcement_channel_id'))}",
        f"GW log: {resolve_channel(channels.get('giveaway_log_channel_id'))}",
        f"Winner ticket log: {resolve_channel(channels.get('winner_ticket_log_channel_id'))}",
        f"Winner category: {resolve_channel(channels.get('winner_ticket_category_id'))}",
        f"General category: {resolve_channel(channels.get('general_ticket_category_id'))}",
        f"Staff report category: {resolve_channel(channels.get('staff_report_category_id'))}",
    )))
    add("💬 Additional channels", "\n".join((
        f"Reopened ticket category: {resolve_channel(channels.get('reopen_ticket_category_id'))}",
        f"Ticket move categories: {resolve_channel_list(channels.get('ticket_move_category_ids'))}",
        f"Handover categories: {resolve_channel_list(channels.get('handover_category_ids'))}",
        f"Public suggestions: {resolve_channel(channels.get('suggestions_channel_id'))}",
        f"Staff suggestion review: {resolve_channel(channels.get('suggestions_review_channel_id'))}",
    )))
    add("📋 Logging", "\n".join((
        f"Log channel: {resolve_channel(logs.get('channel_id'))}",
        f"Enabled events: {sum(value is True for value in log_events.values())}/{len(log_events)}",
    )))
    return embed


def build_config_permissions_embed(guild, cfg: dict) -> discord.Embed:
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}

    def role_names(key):
        values = roles.get(key)
        if not isinstance(values, (list, tuple)):
            return "No roles configured"
        names = []
        for value in values[:8]:
            role_id = _valid_config_id(value)
            if role_id is None:
                names.append("invalid role ID")
                continue
            role = guild.get_role(int(role_id))
            names.append(str(getattr(role, "name", f"missing {role_id}"))[:80])
        if len(values) > 8:
            names.append(f"+{len(values) - 8} more")
        return _bounded_display(names)

    manager_ids = roles.get("manager_role_ids", [])
    high_ids = roles.get("high_staff_role_ids", [])
    manager_roles = [guild.get_role(int(value)) for value in manager_ids if _valid_config_id(value)] if isinstance(manager_ids, (list, tuple)) else []
    high_roles = [guild.get_role(int(value)) for value in high_ids if _valid_config_id(value)] if isinstance(high_ids, (list, tuple)) else []
    manager_roles = [role for role in manager_roles if role is not None]
    high_roles = [role for role in high_roles if role is not None]
    manager_note = (
        "Configured Manager roles and roles ranked above the lowest existing configured Manager role qualify."
        if manager_roles else "No Manager hierarchy is inferred without an existing configured Manager role."
    )
    high_note = (
        "Configured High Staff roles and roles ranked above the lowest existing configured High Staff role qualify."
        if high_roles else "No High Staff hierarchy is inferred without an existing configured High Staff role."
    )
    embed = discord.Embed(
        title="🔐 Configuration permissions",
        description="Access is checked by each command; server and channel permissions can impose further limits.",
        color=0x5865f2,
    )
    embed.add_field(name="Exact configuration access", value=f"Manager role: {role_names('manager_role_ids')}\nAlso: server owner and Discord Administrator. Higher roles alone do not inherit access to /config, reset, or Manager-role editing.", inline=False)
    embed.add_field(name="Manager+ commands", value=f"{manager_note} Owner and Discord Administrator also qualify.", inline=False)
    embed.add_field(name="High Staff+ commands", value=f"{high_note} Manager+, owner, and Discord Administrator also qualify.", inline=False)
    embed.add_field(name="Blacklist commands", value="High Staff+ and configured bot operators qualify. Operator status alone does not grant /config access.", inline=False)
    embed.add_field(name="Configured tiers", value=f"High Staff: {role_names('high_staff_role_ids')}\nManager+: {role_names('manager_role_ids')}\nStaff Team: {role_names('staff_team_role_ids')}", inline=False)
    return embed


def build_page_embed(page: str, cfg: dict, number: int = 0) -> discord.Embed:
    specs = PAGES.get(page, [])
    total = max(1, len(specs))
    embed = discord.Embed(title=PAGE_TITLES.get(page, page),
        description=("Choose a setting below, then use its control to change it. Changes save automatically." + (" Use the question buttons below to edit each ticket panel’s form." if page=="tickets" else "")), color=0x5865f2)
    for spec in specs[number:number + 1]:
        value = cfg.get(spec.get('section'), {}).get(spec.get('key'))
        if spec.get('kind') == 'logevent':
            value = cfg['logs']['enabled'].get(spec['event'], True)
        if isinstance(value, bool): value = 'Enabled' if value else 'Disabled'
        elif isinstance(value, list): value = ', '.join(f'<@&{x}>' for x in value) if value else 'None'
        elif spec.get('kind') == 'channel': value = f'<#{value}>' if value else 'None'
        else: value = str(value) if value is not None else 'None'
        embed.add_field(name=spec['label'][:256], value=value[:1024] or 'None', inline=False)
    embed.set_footer(text=f"Page {number + 1}/{total} · configured Manager role / Discord administrator / owner")
    return embed


# --------------------------------------------------------------------------- #
# Dashboard
# --------------------------------------------------------------------------- #
DASH_BUTTONS = [
    ("tickets", "🎫 Tickets", discord.ButtonStyle.primary),
    ("giveaways", "🎁 Giveaways", discord.ButtonStyle.primary),
    ("roles", "👥 Roles", discord.ButtonStyle.primary),
    ("channels", "💬 Channels", discord.ButtonStyle.primary),
    ("logs", "📋 Logging", discord.ButtonStyle.primary),
    ("permissions", "🔐 Permissions", discord.ButtonStyle.primary),
    ("blacklist", "🚫 Blacklist", discord.ButtonStyle.danger),
    ("moderation", "🛡️ Moderation", discord.ButtonStyle.primary),
    ("onboarding", "📘 Onboarding", discord.ButtonStyle.primary),
    ("aio", "⚙️ Update Configuration", discord.ButtonStyle.success),
    ("view", "👁️ View", discord.ButtonStyle.secondary),
    ("reset", "🗑️ Reset", discord.ButtonStyle.secondary),
]


class DashButton(ui.Button):
    def __init__(self, page: str, label: str, style: discord.ButtonStyle, bot):
        super().__init__(label=label, style=style, custom_id=f"dash:{page}")
        self.page = page
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("ConfigDashboard")
        if cog is None:
            return
        return await cog.handle_dashboard_button(interaction, self.page)


class DashboardView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=None)
        for page, label, style in DASH_BUTTONS:
            self.add_item(DashButton(page, label, style, bot))


# --------------------------------------------------------------------------- #
# Dropdowns
# --------------------------------------------------------------------------- #
class ConfigSelect(ui.Select):
    """Dropdown bound to one config key. Saves on change."""

    def __init__(self, spec: dict, view: "ConfigPageView"):
        self.spec = spec
        self.page_view = view
        self.bot = view.bot
        self.section = spec["section"]
        self.key = spec["key"]
        self.kind = spec["kind"]
        self.label_text = spec["label"]
        current = view.cfg[self.section].get(self.key)
        if self.kind == "logevent":
            current = bool(view.cfg["logs"]["enabled"].get(spec["event"], True))
        options = self._build_options(current)
        multiple = self.kind == "roles"
        super().__init__(
            placeholder=self.label_text[:100],
            options=options,
            custom_id=f"cfg:{view.page}:{self.key}" + (f":{self.spec['event']}" if self.kind == "logevent" else ""),
            min_values=1,
            max_values=min(25, len(options)) if multiple else 1,
        )

    def _build_options(self, current):
        guild = self.page_view.guild
        if self.kind == "roles":
            opts = [discord.SelectOption(label="— None —", value="0")]
            for r in sorted([r for r in guild.roles if r.id != guild.id], key=lambda r: r.position, reverse=True)[:24]:
                opts.append(discord.SelectOption(label=f"{r.name} ({r.id})", value=str(r.id)))
            current_list = [str(x) for x in (current or [])]
            for o in opts:
                if o.value in current_list:
                    o.default = True
            for cid in current_list:
                if cid != "0" and not any(o.value == cid for o in opts):
                    opts.append(discord.SelectOption(label=f"{cid} (configured)", value=cid, default=True))
            return opts[:25]
        if self.kind == "channel":
            opts = [discord.SelectOption(label="— None —", value="0")]
            for c in [c for c in guild.channels if isinstance(c, discord.CategoryChannel)][:12]:
                opts.append(discord.SelectOption(label=f"📁 {c.name}", value=str(c.id)))
            for c in [c for c in guild.channels if isinstance(c, discord.TextChannel)][:12]:
                opts.append(discord.SelectOption(label=f"📄 {c.name}", value=str(c.id)))
            cur = str(current) if current else "0"
            for o in opts:
                if o.value == cur:
                    o.default = True
            if cur != "0" and not any(o.value == cur for o in opts):
                opts.append(discord.SelectOption(label=f"{cur} (configured)", value=cur, default=True))
            return opts[:25]
        if self.kind == "bool" or self.kind == "logevent":
            cur = bool(current)
            return [
                discord.SelectOption(label=f"{self.label_text}: Enabled"[:100], value="true", default=cur),
                discord.SelectOption(label=f"{self.label_text}: Disabled"[:100], value="false", default=not cur),
            ]
        if self.kind == "int":
            values = list(self.spec.get("options") or [])
            cur = int(current) if current else None
            if cur is not None and cur not in values:
                values = [cur] + values
            return [
                discord.SelectOption(label=f"{v} {self._duration_label(v)}", value=str(v), default=(str(v) == str(cur)))
                for v in values
            ]
        return []

    @staticmethod
    def _duration_label(seconds: int) -> str:
        try:
            from core.utils import fmt_duration
            return fmt_duration(seconds)
        except Exception:
            return ""

    async def callback(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("ConfigDashboard")
        if cog is None:
            return
        return await cog.handle_config_select(interaction, self)


class RoleSettingSelect(ui.RoleSelect):
    def __init__(self, spec, view):
        self.spec, self.page_view, self.bot = spec, view, view.bot
        self.section, self.key, self.kind, self.label_text = spec['section'], spec['key'], 'roles', spec['label']
        super().__init__(placeholder=self.label_text[:100], min_values=0, max_values=25,
                         custom_id=f"role:{view.page}:{self.key}")

    async def callback(self, interaction):
        await self.bot.get_cog('ConfigDashboard').handle_config_select(interaction, self)

class ChannelSettingSelect(ui.ChannelSelect):
    def __init__(self, spec, view):
        self.spec, self.page_view, self.bot = spec, view, view.bot
        self.section, self.key, self.kind, self.label_text = spec['section'], spec['key'], 'channel', spec['label']
        types = [discord.ChannelType.category] if self.key.endswith('category_id') else [discord.ChannelType.text]
        super().__init__(placeholder=self.label_text[:100], channel_types=types, min_values=0, max_values=1,
                         custom_id=f"channel:{view.page}:{self.key}")

    async def callback(self, interaction):
        await self.bot.get_cog('ConfigDashboard').handle_config_select(interaction, self)

# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #
class TextSettingModal(SafeModal):
    def __init__(self, page: str, section: str, key: str, modal_label: str, hint: str, current, bot, allow_empty=False):
        super().__init__(title=modal_label)
        self.page = page
        self.section = section
        self.key = key
        self.modal_label = modal_label
        self.allow_empty = allow_empty
        self.bot = bot
        self.input = discord.ui.TextInput(
            label=hint or modal_label,
            default=str(current) if current else "",
            required=not allow_empty,
            max_length=200,
        )
        self.add_item(self.input)

    async def on_submit(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("ConfigDashboard")
        if cog is None:
            return
        return await cog.handle_text_modal(interaction, self)


class ModalButton(ui.Button):
    def __init__(self, page: str, key: str, label: str, bot):
        super().__init__(label=label, style=discord.ButtonStyle.secondary, custom_id=f"modal:{page}:{key}")
        self.page = page
        self.key = key
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("ConfigDashboard")
        if cog is None:
            return
        return await cog.handle_modal_button(interaction, self.page, self.key)


class BackButton(ui.Button):
    def __init__(self, bot):
        super().__init__(label="🚪 Back to Dashboard", style=discord.ButtonStyle.secondary, custom_id="back:dashboard")
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        cog = self.bot.get_cog("ConfigDashboard")
        if cog is None:
            return
        return await cog.open_dashboard(interaction)


# --------------------------------------------------------------------------- #
# Page view
# --------------------------------------------------------------------------- #
class PageButton(ui.Button):
    def __init__(self, bot, page, number, label):
        super().__init__(label=label, style=discord.ButtonStyle.secondary, row=4)
        self.bot, self.page, self.number = bot, page, number

    async def callback(self, interaction):
        if not await can_manage_exact_config(self.bot, interaction):
            return await interaction.response.send_message("Configured Manager role or Discord administrator required.", ephemeral=True)
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        view = ConfigPageView(self.page, self.bot, cfg, interaction.guild, self.number)
        await interaction.response.edit_message(embed=build_page_embed(self.page, cfg, self.number), view=view)

class SettingPicker(ui.Select):
    def __init__(self, page, bot, number):
        self.page, self.bot = page, bot
        specs = PAGES.get(page, [])
        options = [discord.SelectOption(label=spec['label'][:100], value=str(index), default=(index == number)) for index, spec in enumerate(specs[:25])]
        super().__init__(placeholder="Choose a setting to edit", options=options, row=0)

    async def callback(self, interaction):
        if not await can_manage_exact_config(self.bot, interaction):
            return await interaction.response.send_message("Configured Manager role or Discord administrator required.", ephemeral=True)
        number = int(self.values[0])
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        await interaction.response.edit_message(embed=build_page_embed(self.page, cfg, number), view=ConfigPageView(self.page, self.bot, cfg, interaction.guild, number))

class PanelQuestionModal(SafeModal, title='Ticket panel question'):
    position=ui.TextInput(label='Position (1–5)',max_length=1,required=True)
    label=ui.TextInput(label='Label (leave blank to remove)',max_length=45,required=False)
    style=ui.TextInput(label='Style: short or paragraph',default='short',max_length=9,required=False)
    required=ui.TextInput(label='Required: yes or no',default='yes',max_length=3,required=False)
    limit=ui.TextInput(label='Maximum characters (1–1000)',default='100',max_length=4,required=False)
    def __init__(self,bot,panel_key,message_id):
        super().__init__(timeout=600);self.bot=bot;self.panel_key=panel_key;self.message_id=message_id
    async def on_submit(self,interaction):
        if not await can_manage_exact_config(self.bot,interaction): return await interaction.response.send_message('Configured Manager role or Discord administrator required.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if str(cfg['tickets'].get(self.panel_key))!=self.message_id: return await interaction.response.send_message('The panel changed. Reopen this form for the current panel.',ephemeral=True)
        position=self.position.value.strip()
        if not position.isdigit() or not 1<=int(position)<=5:return await interaction.response.send_message('Position must be 1–5.',ephemeral=True)
        group=self.bot.tree.get_command('ticket')
        if group is None:return await interaction.response.send_message('Ticket commands are unavailable. Restart the bot.',ephemeral=True)
        label=self.label.value.strip()
        if not label:
            return await group.get_command('question-remove').callback(group,interaction,self.message_id,int(position))
        style=(self.style.value.strip() or 'short').lower();required=(self.required.value.strip() or 'yes').lower();limit=self.limit.value.strip() or '100'
        if style not in ('short','paragraph') or required not in ('yes','no') or not limit.isdigit() or not 1<=int(limit)<=1000:
            return await interaction.response.send_message('Style must be short or paragraph; required must be yes or no; maximum must be 1–1000.',ephemeral=True)
        choice=app_commands.Choice(name=style,value=style)
        await group.get_command('question-set').callback(group,interaction,self.message_id,int(position),label,choice,required=='yes',int(limit))

class PanelQuestionButton(ui.Button):
    def __init__(self,bot,panel_key,label):
        super().__init__(label=label,style=discord.ButtonStyle.secondary,row=3)
        self.bot=bot;self.panel_key=panel_key
    async def callback(self,interaction):
        if not await can_manage_exact_config(self.bot,interaction): return await interaction.response.send_message('Configured Manager role or Discord administrator required.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id));message_id=cfg['tickets'].get(self.panel_key)
        if not message_id:return await interaction.response.send_message('Post and configure this ticket panel first using /ticket panel.',ephemeral=True)
        await interaction.response.send_modal(PanelQuestionModal(self.bot,self.panel_key,str(message_id)))

class PanelQuestionListButton(ui.Button):
    def __init__(self,bot):
        super().__init__(label='View questions',style=discord.ButtonStyle.secondary,row=3);self.bot=bot
    async def callback(self,interaction):
        if not await can_manage_exact_config(self.bot,interaction): return await interaction.response.send_message('Configured Manager role or Discord administrator required.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        embed=discord.Embed(title='Ticket panel questions',description='Use the Support questions or Report questions buttons to set or remove a position.',color=0x5865f2)
        for label,key in (('Support','panel_message_general'),('Staff report','panel_message_staff')):
            mid=cfg['tickets'].get(key)
            if not mid: text='Panel not configured.'
            else:
                rows=await self.bot.db.fetchall('SELECT * FROM ticket_panel_questions WHERE guild_id=? AND message_id=? ORDER BY position',(str(interaction.guild.id),str(mid)))
                text='\n'.join(f"{r['position']}. {discord.utils.escape_markdown(r['label'])} · {r['style']} · {'required' if r['required'] else 'optional'} · {r['max_length']} characters" for r in rows) or 'Default Subject and Description form.'
            embed.add_field(name=label,value=text[:1024],inline=False)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

class ConfigPageView(SafeView):
    def __init__(self, page: str, bot, cfg: dict, guild: discord.Guild, number: int = 0):
        super().__init__(timeout=900)
        self.page, self.bot, self.cfg, self.guild, self.number = page, bot, cfg, guild, number
        specs = PAGES.get(page, [])
        if specs:
            self.add_item(SettingPicker(page, bot, number))
        for spec in specs[number:number + 1]:
            if "modal" in spec:
                item = ModalButton(page, spec["key"], spec["label"], bot)
            elif spec["kind"] == "roles":
                item = RoleSettingSelect(spec, self)
            elif spec["kind"] == "channel":
                item = ChannelSettingSelect(spec, self)
            else:
                item = ConfigSelect(spec, self)
            item.row = 1
            self.add_item(item)
        if page=='tickets':
            self.add_item(PanelQuestionButton(bot,'panel_message_general','Support questions'))
            self.add_item(PanelQuestionButton(bot,'panel_message_staff','Report questions'))
            self.add_item(PanelQuestionListButton(bot))
        if number > 0:
            self.add_item(PageButton(bot, page, number - 1, "Previous"))
        if number + 1 < len(specs):
            self.add_item(PageButton(bot, page, number + 1, "Next"))
        back = BackButton(bot)
        back.row = 4
        self.add_item(back)


# --------------------------------------------------------------------------- #
# Cog
# --------------------------------------------------------------------------- #
class ConfigDashboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db: Database = bot.db

    # ------------------------------------------------------------------ #
    # Access control
    # ------------------------------------------------------------------ #
    @staticmethod
    async def _deny(interaction: discord.Interaction, message: str = "❌ Only the configured Manager role, the server owner or Discord administrators can change configuration.") -> None:
        try:
            await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ #
    # Dashboard / pages
    # ------------------------------------------------------------------ #
    async def open_dashboard(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        embed = discord.Embed(
            title="🔧 Server Configuration Dashboard",
            description=(
                "Configure the entire bot directly in Discord. Pick a section below.\n\n"
                "⚙️ Only the configured **Manager role**, the server owner or Discord administrators can interact."
            ),
            color=0x5865f2,
        )
        embed.add_field(name="🎫 Tickets", value="Panels, categories, roles, transcripts, limits. Form questions: Tickets page buttons or /ticket question-set", inline=True)
        embed.add_field(name="🎁 Giveaways", value="Defaults, notifications, winner tickets", inline=True)
        embed.add_field(name="👥 Roles", value="All authorised roles (by ID)", inline=True)
        embed.add_field(name="💬 Channels", value="Panels, categories, log channels", inline=True)
        embed.add_field(name="📋 Logging", value="Per-event logging toggles", inline=True)
        embed.add_field(name="🔐 Permissions", value="Current effective permission roles", inline=True)
        embed.add_field(name="🚫 Blacklist", value="Blacklist rules; management requires High Staff+", inline=True)
        embed.add_field(name="🛡️ Moderation", value="Command-specific roles and proof log channel", inline=True)
        embed.add_field(name="📣 Announcements", value="Manager+ can opt into mentions with the /announce command toggle", inline=True)
        embed.add_field(name="📘 Onboarding", value="Staff panels and optional role-specific resources", inline=True)
        embed.add_field(name="⚙️ Update Configuration", value="Preview and create missing channels; no moves or deletions", inline=True)
        embed.add_field(name="👁️ View", value="Show current configuration", inline=True)
        embed.add_field(name="🗑️ Reset", value="Reset a section to defaults", inline=True)
        embed.set_footer(text="Settings persist locally per server")
        await interaction.response.send_message(embed=embed, view=DashboardView(self.bot), ephemeral=True)

    async def handle_dashboard_button(self, interaction: discord.Interaction, page: str) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        if page == 'moderation':
            from cogs.moderation_ui import open_moderation
            return await open_moderation(self.bot,interaction)
        if page == 'onboarding':
            from cogs.onboarding_config_ui import open_menu
            return await open_menu(self.bot,interaction)
        if page == 'aio':
            from cogs.aio_update import open_update
            return await open_update(self.bot,interaction)
        if page in ("view", "permissions"):
            return await self.open_config_view(interaction)
        if page == "reset":
            return await self.open_reset(interaction, "all")
        await self.open_page(interaction, page)

    async def open_page(self, interaction: discord.Interaction, page: str) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        cfg = await load_config(self.db, str(interaction.guild.id))
        embed = build_page_embed(page, cfg)
        view = ConfigPageView(page, self.bot, cfg, interaction.guild)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    # ------------------------------------------------------------------ #
    # ConfigSelect handler
    # ------------------------------------------------------------------ #
    async def handle_config_select(self, interaction: discord.Interaction, select: ConfigSelect) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        guild = interaction.guild
        cfg = await load_config(self.db, str(guild.id))
        values = list(select.values)
        await interaction.response.defer(ephemeral=True, thinking=True)

        if select.kind == "roles":
            new_val = [str(v.id) for v in values]
        elif select.kind == "channel":
            new_val = str(values[0].id) if values else None
        elif select.kind == "bool" or select.kind == "logevent":
            if select.kind == "logevent":
                new_val = values[0] == "true"
                cfg["logs"]["enabled"][select.spec["event"]] = new_val
            else:
                new_val = values[0] == "true"
                cfg[select.section][select.key] = new_val
        else:
            new_val = int(values[0])

        if select.kind != "logevent":
            old = cfg[select.section].get(select.key)
            cfg[select.section][select.key] = new_val

        await save_config(self.db, str(guild.id), cfg)
        await self.bot.log_event(
            guild, "config_changed",
            f"**{select.label_text}** changed to `{new_val}`.",
            fields=[("Section", select.section), ("Setting", select.key)],
        )
        await self.bot.storage.sync_database()

        # Refresh the page message
        new_view = ConfigPageView(select.page_view.page, self.bot, cfg, guild, select.page_view.number)
        try:
            await interaction.message.edit(view=new_view, embed=build_page_embed(select.page_view.page, cfg, select.page_view.number))
        except discord.HTTPException:
            pass

        # Panels reference channels/roles → refresh them
        if select.section in ("channels", "roles"):
            try:
                await self.bot.refresh_panels()
            except Exception as exc:  # noqa: BLE001
                log.debug("panel refresh after config change failed: %s", exc)

        await interaction.followup.send(
            f"✅ Saved: **{select.label_text}** → `{new_val}`", ephemeral=True
        )

    # ------------------------------------------------------------------ #
    # Modal handlers
    # ------------------------------------------------------------------ #
    async def handle_modal_button(self, interaction: discord.Interaction, page: str, key: str) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        spec = next((s for s in PAGES.get(page, []) if s.get("key") == key), None)
        if spec is None:
            return await self._deny(interaction, "❌ Unknown setting.")
        cfg = await load_config(self.db, str(interaction.guild.id))
        current = cfg[spec["section"]].get(spec["key"])
        allow_empty = spec.get("key") == "entry_requirement"
        modal = TextSettingModal(
            page, spec["section"], spec["key"], spec["modal_label"], spec.get("hint", ""),
            current, self.bot, allow_empty=allow_empty,
        )
        await interaction.response.send_modal(modal)

    async def handle_text_modal(self, interaction: discord.Interaction, modal: TextSettingModal) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        cfg = await load_config(self.db, str(interaction.guild.id))
        value = modal.input.value.strip() or None
        cfg[modal.section][modal.key] = value
        await save_config(self.db, str(interaction.guild.id), cfg)
        await self.bot.log_event(
            interaction.guild, "config_changed",
            f"**{modal.modal_label}** set to `{value}`.",
            fields=[("Section", modal.section), ("Setting", modal.key)],
        )
        await self.bot.storage.sync_database()

        # Refresh the page message if it is still visible
        try:
            index = next((i for i, spec in enumerate(PAGES.get(modal.page, [])) if spec.get('key') == modal.key), 0)
            page_view = ConfigPageView(modal.page, self.bot, cfg, interaction.guild, index)
            if interaction.message is not None:
                await interaction.message.edit(view=page_view, embed=build_page_embed(modal.page, cfg, index))
        except discord.HTTPException:
            pass

        await interaction.response.send_message(
            f"✅ Saved: **{modal.modal_label}** → `{value}`", ephemeral=True
        )

    # ------------------------------------------------------------------ #
    # View current configuration
    # ------------------------------------------------------------------ #
    async def open_config_view(self, interaction: discord.Interaction) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        guild = interaction.guild
        cfg = await load_config(self.db, str(guild.id))
        embed = build_config_view_embed(guild, cfg)
        await interaction.response.send_message(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    async def open_config_permissions(self, interaction: discord.Interaction) -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        guild = interaction.guild
        cfg = await load_config(self.db, str(guild.id))
        embed = build_config_permissions_embed(guild, cfg)
        await interaction.response.send_message(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    # ------------------------------------------------------------------ #
    # Reset
    # ------------------------------------------------------------------ #
    async def open_reset(self, interaction: discord.Interaction, section: str = "all") -> None:
        if not await can_manage_exact_config(self.bot, interaction):
            return await self._deny(interaction)
        if section not in CONFIG_RESET_SECTIONS:
            return await interaction.response.send_message(
                "Choose a supported section: all, tickets, giveaways, roles, channels, logs, or blacklists.",
                ephemeral=True,
            )

        class ResetModal(SafeModal):
            def __init__(self):
                super().__init__(title=f"Reset {section}")
                self.confirm = discord.ui.TextInput(
                    label=f"Type RESET to confirm resetting '{section}'",
                    required=True,
                    max_length=10,
                )
                self.add_item(self.confirm)

            async def on_submit(self, sub_interaction):
                if not await can_manage_exact_config(self_bot, sub_interaction):
                    return await sub_interaction.response.send_message("Configured Manager role or Discord administrator required.", ephemeral=True)
                if self.confirm.value.strip() != "RESET":
                    return await sub_interaction.response.send_message(
                        "❌ Confirmation text was not 'RESET'. Nothing was changed.", ephemeral=True
                    )
                guild = sub_interaction.guild
                cfg = await load_config(self_bot.db, str(guild.id))
                if section == "all":
                    cfg = reset_section(cfg, "tickets")
                    cfg = reset_section(cfg, "giveaways")
                    cfg = reset_section(cfg, "roles")
                    cfg = reset_section(cfg, "channels")
                    cfg = reset_section(cfg, "logs")
                    cfg = reset_section(cfg, "blacklists")
                else:
                    cfg = reset_section(cfg, section)
                await save_config(self_bot.db, str(guild.id), cfg)
                await self_bot.log_event(
                    guild, "config_changed",
                    f"Configuration section '{section}' reset to defaults by {sub_interaction.user.mention}.",
                )
                await self_bot.storage.sync_database()
                await sub_interaction.response.send_message(
                    f"✅ Section '{section}' has been reset to defaults.", ephemeral=True
                )
                await self_bot.refresh_panels()

        # inject bot reference (closure trick)
        self_bot = self.bot
        modal = ResetModal()
        await interaction.response.send_modal(modal)

    # ------------------------------------------------------------------ #
    # Slash commands
    # ------------------------------------------------------------------ #
    class ConfigGroup(app_commands.Group):
        def __init__(self, cog: "ConfigDashboard"):
            super().__init__(name="config", description="Open the interactive configuration dashboard", default_permissions=None)
            self.cog = cog

        @app_commands.command(name="sync", description="Resync slash commands for this bot")
        async def cfg_sync(self, interaction: discord.Interaction):
            if not await can_manage_exact_config(self.cog.bot, interaction):
                return await interaction.response.send_message('Configured Manager role or Discord administrator required to resync commands.', ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                commands = await self.cog.bot.sync_global_commands()
                if commands is None:
                    return await interaction.followup.send('Global command sync failed. Check the console and the bot installation scope, then retry.', ephemeral=True)
                if not await self.cog.bot.sync_guild_commands(interaction.guild):
                    return await interaction.followup.send('Global commands synced, but server-specific admin commands failed. Check the console and installation scope.', ephemeral=True)
            except discord.HTTPException:
                log.exception('Manual command sync failed for guild %s', interaction.guild.id)
                return await interaction.followup.send('Could not resync commands. Check the bot console and its applications.commands installation scope.', ephemeral=True)
            await interaction.followup.send(f'Synced {len(commands)} global commands, removed old server-specific feature copies, and registered server-specific admin commands. Discord may take time to refresh global commands.', ephemeral=True)

        @app_commands.command(name="check", description="Check roles, bot permissions, channels and report visibility")
        async def cfg_check(self, interaction: discord.Interaction):
            from cogs.setup_check import check_setup
            await check_setup(self.cog, interaction)

        @app_commands.command(name="aio", description="Preview creation of missing bot channels")
        async def cfg_aio(self, interaction: discord.Interaction):
            from cogs.aio_update import open_update
            await open_update(self.cog.bot, interaction)

        @app_commands.command(name="aio-status", description="View unconfirmed channel creation operations")
        async def cfg_aio_status(self,interaction:discord.Interaction):
            if not await can_manage_exact_config(self.cog.bot,interaction):return await self.cog._deny(interaction)
            rows=await self.cog.db.fetchall("SELECT * FROM aio_channel_intents WHERE guild_id=? AND state!='done' ORDER BY config_key",(str(interaction.guild.id),))
            text='No unconfirmed setup creates.' if not rows else '\n'.join(f"{r['config_key']} · {r['channel_name']} · {r['state']} · ID {r['channel_id'] or 'unknown'}" for r in rows)
            await interaction.response.send_message(text[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

        @app_commands.command(name="aio-resolve", description="Review an unconfirmed channel creation")
        @app_commands.describe(item="Configuration key shown by aio-status",channel_id="ID of the existing channel you inspected",confirm_missing="After inspecting Discord, confirm no channel exists")
        async def cfg_aio_resolve(self,interaction:discord.Interaction,item:str,channel_id:str=None,confirm_missing:bool=False):
            from cogs.aio_update import resolve_intent,actor_can_create
            if not await can_manage_exact_config(self.cog.bot,interaction) or not actor_can_create(interaction):return await self.cog._deny(interaction)
            if channel_id and not channel_id.isdigit():return await interaction.response.send_message('Channel ID must be numeric.',ephemeral=True)
            await interaction.response.defer(ephemeral=True,thinking=True)
            try:result=await resolve_intent(self.cog.bot,interaction,item,discord.Object(id=int(channel_id)) if channel_id else None,confirm_missing)
            except (discord.HTTPException,discord.ClientException,ValueError):result='Could not verify Discord state. Nothing was changed.'
            await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

        @app_commands.command(name="dashboard", description="Open the configuration dashboard")
        async def cfg_dashboard(self, interaction: discord.Interaction):
            await self.cog.open_dashboard(interaction)

        @app_commands.command(name="tickets", description="Configure ticket settings")
        async def cfg_tickets(self, interaction: discord.Interaction):
            await self.cog.open_page(interaction, "tickets")

        @app_commands.command(name="giveaways", description="Configure giveaway settings")
        async def cfg_giveaways(self, interaction: discord.Interaction):
            await self.cog.open_page(interaction, "giveaways")

        @app_commands.command(name="roles", description="Configure roles")
        async def cfg_roles(self, interaction: discord.Interaction):
            await self.cog.open_page(interaction, "roles")

        @app_commands.command(name="channels", description="Configure channels")
        async def cfg_channels(self, interaction: discord.Interaction):
            await self.cog.open_page(interaction, "channels")

        @app_commands.command(name="logs", description="Configure logging")
        async def cfg_logs(self, interaction: discord.Interaction):
            await self.cog.open_page(interaction, "logs")

        @app_commands.command(name="permissions", description="View current permissions")
        async def cfg_permissions(self, interaction: discord.Interaction):
            await self.cog.open_config_permissions(interaction)

        @app_commands.command(name="blacklist", description="Configure blacklist settings")
        async def cfg_blacklist(self, interaction: discord.Interaction):
            await self.cog.open_page(interaction, "blacklist")

        @app_commands.command(name="view", description="View current configuration")
        async def cfg_view(self, interaction: discord.Interaction):
            await self.cog.open_config_view(interaction)

        @app_commands.command(name="reset", description="Reset configuration sections")
        @app_commands.describe(section="Section to reset, or 'all'")
        @app_commands.choices(section=[
            app_commands.Choice(name="All supported sections", value="all"),
            app_commands.Choice(name="Tickets", value="tickets"),
            app_commands.Choice(name="Giveaways", value="giveaways"),
            app_commands.Choice(name="Roles", value="roles"),
            app_commands.Choice(name="Channels", value="channels"),
            app_commands.Choice(name="Logs", value="logs"),
            app_commands.Choice(name="Blacklists", value="blacklists"),
        ])
        async def cfg_reset(self, interaction: discord.Interaction, section: str = "all"):
            await self.cog.open_reset(interaction, section)


async def setup(bot):
    cog = ConfigDashboard(bot)
    await bot.add_cog(cog)
