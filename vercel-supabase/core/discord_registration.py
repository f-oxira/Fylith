"""Minimal command registration for the separate serverless test application.

Registration is deliberately tied to the interaction public key: a bot token
for a different Discord application must never be allowed to replace its
commands from a Preview deployment.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time

import httpx

log = logging.getLogger("serverless.discord_registration")
DISCORD_API = "https://discord.com/api/v10"
_registration_lock = asyncio.Lock()
_last_attempt_at = 0.0
_last_result = False
_last_config_id = b""

# This is only the current migration slice. Keep every registered command
# backed by an actual handler in the Vercel/Supabase code.
def _blacklist_commands(system: str) -> dict:
    subject = "tickets" if system == "ticket" else "giveaways"
    return {
        "type": 2,
        "name": "blacklist",
        "description": f"Manage the {system} blacklist",
        "options": [
            {"type": 1, "name": "view", "description": "View blacklisted users and roles"},
            {"type": 1, "name": "add-role", "description": "Blacklist a role", "options": [
                {"type": 8, "name": "role", "description": "Role to blacklist", "required": True},
                {"type": 3, "name": "reason", "description": "Reason for the blacklist", "required": False, "max_length": 1000},
            ]},
            {"type": 1, "name": "remove-role", "description": "Remove a role from the blacklist", "options": [
                {"type": 8, "name": "role", "description": "Role to remove", "required": True},
            ]},
            {"type": 1, "name": "add", "description": f"Blacklist a user from {subject}", "options": [
                {"type": 6, "name": "user", "description": "User to blacklist", "required": False},
                {"type": 8, "name": "role", "description": "Role to blacklist instead", "required": False},
                {"type": 3, "name": "reason", "description": "Reason for the blacklist", "required": False, "max_length": 1000},
            ]},
            {"type": 1, "name": "remove", "description": f"Remove a user or role from the {subject} blacklist", "options": [
                {"type": 6, "name": "user", "description": "User to un-blacklist", "required": False},
                {"type": 8, "name": "role", "description": "Role to un-blacklist instead", "required": False},
            ]},
            {"type": 1, "name": "list", "description": f"List blacklisted users from {subject}"},
            {"type": 1, "name": "check", "description": f"Check a user's {system} blacklist status", "options": [
                {"type": 6, "name": "user", "description": "User to check", "required": True},
            ]},
        ],
    }

COMMANDS = [
    {"name": "ticket", "description": "Manage tickets", "options": [_blacklist_commands("ticket")]},
    {"name": "gw", "description": "Giveaway management", "options": [_blacklist_commands("giveaway")]},
    {
        "name": "announce",
        "description": "Post a Manager+ server announcement",
        "options": [
            {"type": 1, "name": "plain", "description": "Post plain text", "options": [
                {"type": 3, "name": "message", "description": "Announcement text", "required": True},
                {"type": 7, "name": "channel", "description": "Destination (defaults to this channel)", "required": False, "channel_types": [0, 5]},
                {"type": 5, "name": "mentions", "description": "Allow mentions in this post", "required": False},
            ]},
            {"type": 1, "name": "embed", "description": "Post an embedded announcement", "options": [
                {"type": 3, "name": "title", "description": "Embed title", "required": True},
                {"type": 3, "name": "message", "description": "Announcement text", "required": True},
                {"type": 7, "name": "channel", "description": "Destination (defaults to this channel)", "required": False, "channel_types": [0, 5]},
                {"type": 5, "name": "mentions", "description": "Allow mentions in this post", "required": False},
            ]},
        ],
    },
    {
        "name": "suggestions",
        "description": "Configure server suggestion channels",
        "options": [
            {"type": 1, "name": "channel", "description": "Set the public suggestions channel", "options": [
                {"type": 7, "name": "channel", "description": "Public destination", "required": True, "channel_types": [0, 5]},
            ]},
            {"type": 1, "name": "review-channel", "description": "Set the private Manager+ review channel", "options": [
                {"type": 7, "name": "channel", "description": "Private review destination", "required": True, "channel_types": [0, 5]},
            ]},
        ],
    },
    {
        "name": "fylith",
        "description": "FyLith setup and health-check commands",
        "options": [
            {"type": 1, "name": "status", "description": "Ping FyLith and check latency, uptime, and server setup"},
            {"type": 1, "name": "setup", "description": "Initialize FyLith for this server"},
            {"type": 1, "name": "operator-check", "description": "Check your configured operator access"},
        ],
    },
    {
        "name": "config",
        "description": "View server configuration and permission settings",
        "options": [
            {"type": 1, "name": "view", "description": "View current server configuration"},
            {"type": 1, "name": "check", "description": "Check configured roles, channels, and bot access"},
            {"type": 1, "name": "permissions", "description": "View current permissions and configuration"},
            {"type": 1, "name": "add-manager-role", "description": "Grant a role access to configuration commands", "options": [{"type": 8, "name": "role", "description": "Role to grant Manager access", "required": True}]},
            {"type": 1, "name": "remove-manager-role", "description": "Remove a role's configuration access", "options": [{"type": 8, "name": "role", "description": "Manager role to remove", "required": True}]},
            {
                "type": 1,
                "name": "reset",
                "description": "Reset supported config sections after typed confirmation",
                "options": [{
                    "type": 3,
                    "name": "section",
                    "description": "The section to reset, or all",
                    "required": True,
                    "choices": [
                        {"name": "All supported sections", "value": "all"},
                        {"name": "Tickets", "value": "tickets"},
                        {"name": "Giveaways", "value": "giveaways"},
                        {"name": "Roles", "value": "roles"},
                        {"name": "Channels", "value": "channels"},
                        {"name": "Logs", "value": "logs"},
                        {"name": "Blacklists", "value": "blacklists"},
                    ],
                }],
            },
        ],
    },
]


async def register_test_application_commands() -> bool:
    """Register commands only if token and Preview verification key match.

    Discord's current-application endpoint returns both the application ID and
    verification key, so no separate client ID is needed. A per-instance
    cooldown avoids issuing an API write on every status-page hit.
    """
    global _last_attempt_at, _last_result, _last_config_id
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        return False
    expected_key = os.getenv("DISCORD_PUBLIC_KEY", "").strip().lower()
    config_id = hashlib.sha256(f"{token}\0{expected_key}".encode()).digest()
    if config_id != _last_config_id:
        async with _registration_lock:
            if config_id != _last_config_id:
                _last_config_id = config_id
                _last_attempt_at = 0.0
                _last_result = False
    now = time.monotonic()
    success_ttl = 900.0
    failure_ttl = 30.0
    ttl = success_ttl if _last_result else failure_ttl
    if _last_attempt_at and now - _last_attempt_at < ttl:
        return _last_result

    async with _registration_lock:
        now = time.monotonic()
        ttl = success_ttl if _last_result else failure_ttl
        if _last_attempt_at and now - _last_attempt_at < ttl:
            return _last_result
        _last_result = await _register_once()
        _last_attempt_at = time.monotonic()
        return _last_result


async def _register_once() -> bool:
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    expected_key = os.getenv("DISCORD_PUBLIC_KEY", "").strip().lower()
    if not token:
        return False
    if len(expected_key) != 64 or any(c not in "0123456789abcdef" for c in expected_key):
        log.warning("Skipping test command registration: verification key is not configured.")
        return False

    headers = {"Authorization": f"Bot {token}", "Content-Type": "application/json"}
    timeout = httpx.Timeout(2.0, connect=1.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            application_response = await client.get(
                f"{DISCORD_API}/oauth2/applications/@me", headers=headers
            )
            if application_response.status_code != 200:
                log.warning(
                    "Skipping test command registration: Discord application lookup returned HTTP %s.",
                    application_response.status_code,
                )
                return False
            application = application_response.json()
            if not isinstance(application, dict):
                log.warning("Skipping command registration: Discord returned an invalid application record.")
                return False
            application_id = str(application.get("id", ""))
            actual_key = str(application.get("verify_key", "")).lower()
            if not application_id.isascii() or not application_id.isdecimal() or actual_key != expected_key:
                log.error("Skipping command registration: bot token and Preview public key do not match.")
                return False

            response = await client.put(
                f"{DISCORD_API}/applications/{application_id}/commands",
                headers=headers,
                json=COMMANDS,
            )
            if response.status_code not in (200, 201):
                log.warning(
                    "Test command registration failed with Discord HTTP %s.", response.status_code
                )
                return False
            log.info("Registered %d migration command(s) on the matching test application.", len(COMMANDS))
            return True
        except (httpx.HTTPError, ValueError, TypeError):
            # Never include request headers or response bodies; either could
            # contain sensitive or user-controlled data.
            log.warning("Test command registration failed due to a Discord API/network error.")
            return False
