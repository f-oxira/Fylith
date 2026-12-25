"""The legacy /fylith health, setup-marker, and operator-check commands."""
from __future__ import annotations

import time

import discord
from discord import app_commands

from core.checks import is_operator
from core.database import now_iso
from core.config_store import load_config
from cogs.tickets import sensitive_manager


class FylithGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name="fylith", description="FyLith status and setup commands")
        self.bot = bot

    @app_commands.command(name="status", description="Check FyLith health, latency, uptime, and server setup")
    async def status(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("Use this command inside a server.", ephemeral=True)

        started = getattr(self.bot, "operator_start", None)
        uptime = max(0, int(time.monotonic() - started)) if started is not None else None
        db_started = time.perf_counter()
        try:
            await self.bot.db.fetchone("SELECT 1")
            db_ms = max(0, round((time.perf_counter() - db_started) * 1000))
            database_status = f"Online · {db_ms} ms"
        except Exception:
            database_status = "Unavailable"

        setup = await self.bot.db.fetchone(
            "SELECT initialized_at FROM fylith_guild_setup WHERE guild_id=?",
            (str(guild.id),),
        )
        latency = getattr(self.bot, "latency", None)
        embed = discord.Embed(title="FyLith status", color=0x5865F2)
        embed.add_field(name="Gateway", value="Connected" if self.bot.is_ready() else "Starting", inline=True)
        embed.add_field(name="Discord latency", value=f"{max(0, round(latency * 1000))} ms" if latency is not None else "Unknown", inline=True)
        embed.add_field(name="Database", value=database_status, inline=True)
        embed.add_field(name="Process uptime", value=f"{uptime} seconds" if uptime is not None else "Unknown", inline=True)
        embed.add_field(name="Server setup", value="Initialized" if setup else "Not initialized · run `/fylith setup`", inline=True)
        embed.set_footer(text="Use /config check for detailed server configuration readiness.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="setup", description="Initialize FyLith for this server without changing roles or channels")
    async def setup(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Use this command inside a server.", ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if not sensitive_manager(interaction.user, cfg):
            return await interaction.response.send_message(
                "Only Manager+ and Discord administrators can initialize FyLith.",
                ephemeral=True,
            )
        inserted = await self.bot.db.execute_changed(
            "INSERT OR IGNORE INTO fylith_guild_setup (guild_id, initialized_by, initialized_at) VALUES (?, ?, ?)",
            (str(guild.id), str(interaction.user.id), now_iso()),
        )
        if inserted:
            message = "FyLith has been initialized for this server. No channels, roles, or permissions were changed. Use `/config check` to review server setup."
        else:
            message = "FyLith is already initialized for this server. No settings were changed. Use `/config check` to review server setup."
        await interaction.response.send_message(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="operator-check", description="Check your configured bot-operator access")
    async def operator_check(self, interaction: discord.Interaction):
        if interaction.guild is None:
            return await interaction.response.send_message("Use this command inside a server.", ephemeral=True)
        if is_operator(interaction.user):
            message = "Your Discord account is configured as a bot operator."
        else:
            message = "Your Discord account is not configured as a bot operator."
        await interaction.response.send_message(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
