"""Per-guild configuration storage with defaults."""
from __future__ import annotations

import copy
from typing import Any

from core.database import Database

DEFAULT_CONFIG: dict[str, Any] = {
    # ------------------------------------------------------------------ #
    # Roles (actual Discord role IDs — never role names)
    # ------------------------------------------------------------------ #
    "roles": {
        "staff_team_role_ids": [],
        "high_staff_role_ids": [],
        "manager_role_ids": [],
        "ticket_manager_role_ids": [],
        "ticket_close_role_ids": [],
        "staff_report_access_role_ids": [],
        "giveaway_creator_role_ids": [],
        "giveaway_manager_role_ids": [],
        "giveaway_reroll_role_ids": [],
        "giveaway_end_role_ids": [],
        "giveaway_blacklist_manager_role_ids": [],
        "ticket_blacklist_manager_role_ids": [],
    },
    # ------------------------------------------------------------------ #
    # Channels / categories (actual Discord IDs)
    # ------------------------------------------------------------------ #
    "channels": {
        "general_panel_channel_id": None,
        "staff_panel_channel_id": None,
        "transcript_channel_id": None,
        "ticket_log_channel_id": None,
        "ticket_created_log_channel_id": None,
        "giveaway_announcement_channel_id": None,
        "giveaway_log_channel_id": None,
        "winner_ticket_log_channel_id": None,
        "winner_ticket_category_id": None,
        "general_ticket_category_id": None,
        "reopen_ticket_category_id": None,
        "staff_report_category_id": None,
        "ticket_move_category_ids": [],
        "handover_category_ids": [],
        "suggestions_channel_id": None,
        "suggestions_review_channel_id": None,
    },
    # ------------------------------------------------------------------ #
    # Ticket settings
    # ------------------------------------------------------------------ #
    "stafflist": {"starting_role_id": None},
    "tickets": {
        "max_tickets_per_user": 1,
        "ticket_name_format": "{user_name}",
        "auto_transcript": True,
        "auto_transcript_dm": True,
        "delete_on_close": False,
        "ping_staff_team": True,
        "ping_high_staff": True,
        "ping_manager_on_report": True,
        "panel_message_general": None,
        "panel_message_staff": None,
    },
    # ------------------------------------------------------------------ #
    # Giveaway settings
    # ------------------------------------------------------------------ #
    "giveaways": {
        "default_duration_seconds": 86400,
        "default_winner_count": 1,
        "auto_winner_tickets": True,
        "winner_notify": True,
        "host_notify": True,
        "entry_requirement": None,
    },
    # ------------------------------------------------------------------ #
    # Logging
    # ------------------------------------------------------------------ #
    "logs": {
        "channel_id": None,
        "enabled": {
            "ticket_created": True,
            "ticket_closed": True,
            "transcript_generated": True,
            "transcript_delivered": True,
            "giveaway_created": True,
            "giveaway_completed": True,
            "giveaway_rerolled": True,
            "winner_ticket_created": True,
            "blacklist_added": True,
            "blacklist_removed": True,
            "config_changed": True,
            "permission_changed": True,
        },
    },
    # ------------------------------------------------------------------ #
    # Blacklist settings
    # ------------------------------------------------------------------ #
    "blacklists": {
        "reason_mandatory": True,
        "log_actions": True,
        "log_channel_id": None,
    },
}


def deep_merge(base: dict, override: dict) -> dict:
    """Merge `override` into a copy of `base`, recursively."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


async def load_config(db: Database, guild_id: str) -> dict:
    stored = await db.get_config(guild_id)
    # Migrate the old stock default without changing customised naming formats.
    if stored.get("tickets", {}).get("ticket_name_format") == "support-{user_id}":
        stored["tickets"]["ticket_name_format"] = "{user_name}"
    return deep_merge(DEFAULT_CONFIG, stored)


def reset_section(config: dict, section: str) -> dict:
    """Return a copy of `config` with one section reset to defaults."""
    out = copy.deepcopy(config)
    if section in DEFAULT_CONFIG:
        out[section] = copy.deepcopy(DEFAULT_CONFIG[section])
    return out


async def save_config(db: Database, guild_id: str, data: dict) -> None:
    await db.set_config(guild_id, data)
