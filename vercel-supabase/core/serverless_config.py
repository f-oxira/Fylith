"""Small, fail-closed configuration helpers for the Vercel interaction runtime."""
from __future__ import annotations

import os

MAX_DISCORD_SNOWFLAKE = (1 << 64) - 1


def operator_ids_from_env() -> frozenset[str]:
    """Parse BOT_OPERATOR_IDS as comma-separated Discord snowflakes.

    Invalid entries fail closed rather than silently granting access to a
    partially valid list. Empty configuration means no operators are trusted.
    """
    raw = os.getenv("BOT_OPERATOR_IDS", "")
    if not raw.strip():
        return frozenset()

    parts = [part.strip() for part in raw.split(",")]
    if any(not part or not part.isascii() or not part.isdecimal() for part in parts):
        return frozenset()
    if any(int(part) <= 0 or int(part) > MAX_DISCORD_SNOWFLAKE for part in parts):
        return frozenset()
    return frozenset(parts)
