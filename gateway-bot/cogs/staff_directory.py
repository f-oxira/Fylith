"""Persistent, periodically refreshed public staff lists."""
import asyncio
import logging
import time
import discord
from discord import app_commands
from discord.ext import commands
from core.config_store import load_config, save_config
from cogs.staff import staff_list_tier, tier

log = logging.getLogger('stafflist')
INTERVAL = 12 * 60 * 60

def rank(role):
    return (role.position, -role.id)

def build_staff_embed(guild, cfg, kind):
    groups = {}
    if kind == 'rewards':
        groups = {'Manager+': [], 'High Staff': [], 'Staff': []}
    else:
        try: start = guild.get_role(int(cfg['stafflist']['starting_role_id']))
        except (TypeError, ValueError): start = None
        if not start:
            raise ValueError('Set a starting role first with /stafflist config.')
        roles = sorted((r for r in guild.roles if r.hoist and rank(r) >= rank(start)), key=rank, reverse=True)
        groups = {r.id: [] for r in roles}
        names = {r.id: r.name for r in roles}
    seen = set()
    for member in guild.members:
        if member.bot or member.id in seen: continue
        seen.add(member.id)
        if kind == 'rewards':
            label = staff_list_tier(member, cfg, guild)
        else:
            eligible = [r for r in member.roles if r.id in groups]
            label = max(eligible, key=rank).id if eligible else None
        if label is not None:
            groups[label].append(member)
    embed = discord.Embed(title='Staff list' if kind == 'rewards' else 'Staff list · roles', description='Each person appears once under their highest qualifying role or tier.', color=0x5865f2)
    count = 0; field_count = 0; remaining = 120
    for key, members in groups.items():
        if kind == 'roles' and not members: continue
        label = str(key) if kind == 'rewards' else names[key]
        members.sort(key=lambda m: (-max((r.position for r in m.roles), default=0), min((r.id for r in m.roles if r.position == max((q.position for q in m.roles), default=0)), default=0), m.display_name.casefold(), m.id))
        shown = members[:remaining]; remaining -= len(shown); count += len(members)-len(shown)
        lines = [m.mention for m in shown] or ['None shown']
        pages = []; page = ''
        for line in lines:
            if len(page) + len(line) + 1 > 900:
                pages.append(page);page=''
            page += ('\n' if page else '') + line
        if page: pages.append(page)
        for index, page in enumerate(pages):
            if field_count >= 20 or len(embed) + len(label) + len(page) > 5500:
                count += len(shown); break
            embed.add_field(name=(label if not index else label+' (continued)')[:256],value=page,inline=False);field_count += 1
    if not field_count: embed.description += '\nNo qualifying members found.'
    if count: embed.set_footer(text='List truncated to fit Discord limits. Some members or roles are not shown.')
    return embed

class StaffDirectory(commands.Cog):
    def __init__(self, bot): self.bot=bot; self._task=None
    async def cog_load(self):
        # Refresh older reward posts after startup without creating new messages.
        await self.bot.db.execute("UPDATE staff_list_posts SET next_check=0 WHERE kind='rewards'")
        self._task=asyncio.create_task(self._loop())
    async def cog_unload(self):
        if self._task:
            self._task.cancel()
            try: await self._task
            except asyncio.CancelledError: pass
    async def _loop(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot, 'runtime', None), 'emergency', False): await self.refresh_due()
            except Exception: log.exception('Staff list refresh cycle failed')
            await asyncio.sleep(300)
    async def refresh_due(self):
        now=int(time.time())
        rows=await self.bot.db.fetchall('SELECT * FROM staff_list_posts WHERE next_check<=?',(now,))
        for row in rows:
            if getattr(getattr(self.bot, 'runtime', None), 'emergency', False): break
            try:
                guild=self.bot.get_guild(int(row['guild_id']))
                if guild is None: continue
                if not guild.chunked: await guild.chunk(cache=True)
                cfg=await load_config(self.bot.db,str(guild.id))
                embed=build_staff_embed(guild,cfg,row['kind'])
                channel=guild.get_channel(int(row['channel_id'])) or await guild.fetch_channel(int(row['channel_id']))
                message=await channel.fetch_message(int(row['message_id']))
                # Compare only our rendered content; Discord may add metadata.
                def signature(e):
                    d=e.to_dict();return (d.get('title'),d.get('description'),d.get('fields',[]),d.get('footer'))
                if not message.embeds or signature(message.embeds[0]) != signature(embed):
                    await message.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                await self.bot.db.execute('UPDATE staff_list_posts SET next_check=? WHERE message_id=?',(now+INTERVAL,row['message_id']))
            except discord.NotFound:
                await self.bot.db.execute('DELETE FROM staff_list_posts WHERE message_id=?',(row['message_id'],))
            except (discord.HTTPException, discord.ClientException, ValueError):
                log.exception('Could not refresh staff list %s; will retry',row['message_id'])
                await self.bot.db.execute('UPDATE staff_list_posts SET next_check=? WHERE message_id=?',(now+300,row['message_id']))
    async def post(self, interaction, kind):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("This command is for server members.", ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if tier(interaction.user, cfg) not in ("manager", "admin"):
            return await interaction.response.send_message("Only Manager+ can post staff lists.", ephemeral=True)

        await interaction.response.defer(thinking=True)
        try:
            if not guild.chunked:
                await guild.chunk(cache=True)
            cfg = await load_config(self.bot.db, str(guild.id))
            embed = build_staff_embed(guild, cfg, kind)
        except ValueError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        except (discord.HTTPException, discord.ClientException):
            log.exception("Could not load members for staff list in guild %s", guild.id)
            return await interaction.followup.send(
                "Could not load the complete member list. Check the bot's Server Members intent in both the Discord Developer Portal and its runtime, then restart the bot.",
                ephemeral=True,
            )

        channel = interaction.channel
        if channel is None:
            return await interaction.followup.send("Could not find the channel to post the staff list in.", ephemeral=True)
        try:
            # A normal bot message can be edited indefinitely; interaction webhooks expire.
            message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            log.warning("Bot cannot post staff list in guild %s channel %s", guild.id, getattr(channel, "id", "unknown"))
            return await interaction.followup.send(
                "I cannot post here. Grant the bot Send Messages and Embed Links in this channel, then try again.",
                ephemeral=True,
            )
        except (discord.HTTPException, discord.ClientException):
            log.exception("Could not post staff list in guild %s channel %s", guild.id, getattr(channel, "id", "unknown"))
            return await interaction.followup.send("Discord rejected the staff-list post. Check the bot's channel permissions and try again.", ephemeral=True)

        try:
            await self.bot.db.execute(
                "INSERT INTO staff_list_posts(guild_id,channel_id,message_id,kind,next_check) VALUES(?,?,?,?,?)",
                (str(guild.id), str(channel.id), str(message.id), kind, int(time.time()) + INTERVAL),
            )
        except Exception:
            # Do not delete a public message after the send succeeded. Tell the
            # operator that only automatic refresh tracking failed.
            log.exception("Staff list %s posted but could not be registered for refresh", message.id)
            return await interaction.followup.send(
                f"The staff list was posted, but automatic refresh could not be enabled. Message ID: `{message.id}`.",
                ephemeral=True,
            )
        await interaction.followup.send("Staff list posted; it will be checked every 12 hours.", ephemeral=True)

    async def preview(self, interaction, kind):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("This command is for server members.", ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if tier(interaction.user, cfg) not in ("manager", "admin"):
            return await interaction.response.send_message("Only Manager+ can preview staff lists.", ephemeral=True)
        if kind not in ("rewards", "roles"):
            return await interaction.response.send_message("Choose the rewards or roles list.", ephemeral=True)

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if not guild.chunked:
                await guild.chunk(cache=True)
            cfg = await load_config(self.bot.db, str(guild.id))
            embed = build_staff_embed(guild, cfg, kind)
        except ValueError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        except (discord.HTTPException, discord.ClientException):
            log.exception("Could not load members for staff-list preview in guild %s", guild.id)
            return await interaction.followup.send(
                "Could not load the complete member list. Check the bot's Server Members intent in both the Developer Portal and runtime, then restart the bot.",
                ephemeral=True,
            )
        embed.set_footer(text=(embed.footer.text + " · Private preview; nothing was posted")[:2048] if embed.footer else "Private preview; nothing was posted")
        await interaction.followup.send(
            content="Private preview only; no public message was created.",
            embed=embed,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def status(self, interaction):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("This command is for server members.", ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if tier(interaction.user, cfg) not in ("manager", "admin"):
            return await interaction.response.send_message("Only Manager+ can inspect staff-list setup.", ephemeral=True)

        staff_cfg = cfg.get("stafflist", {})
        raw_start_role_id = staff_cfg.get("starting_role_id") if isinstance(staff_cfg, dict) else None
        start_role = guild.get_role(int(raw_start_role_id)) if str(raw_start_role_id or "").isdecimal() else None
        qualifying_roles = (
            [role for role in guild.roles if role.hoist and rank(role) >= rank(start_role)]
            if start_role is not None else []
        )
        member_count = getattr(guild, "member_count", None)
        cached_count = len(getattr(guild, "members", ()))
        intent_enabled = bool(getattr(getattr(self.bot, "intents", None), "members", False))
        channel = interaction.channel
        bot_member = getattr(guild, "me", None)
        if channel is not None and bot_member is not None:
            permissions = channel.permissions_for(bot_member)
            can_send = permissions.send_messages or getattr(permissions, "send_messages_in_threads", False)
            send_access = "yes" if can_send else "no"
            embed_access = "yes" if permissions.embed_links else "no"
        else:
            send_access = embed_access = "unknown"
        tracked = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS count FROM staff_list_posts WHERE guild_id=?", (str(guild.id),)
        )
        checks = [
            f"Starting role: {start_role.mention if start_role else 'not configured or missing'}",
            f"Displayed roles at/above it: {len(qualifying_roles)}",
            f"Member cache: {cached_count} cached"
            + (f" of {member_count}" if member_count is not None else "")
            + (" (complete)" if getattr(guild, "chunked", False) else " (not yet chunked)"),
            f"Server Members intent requested by this bot: {'yes' if intent_enabled else 'no'}",
            f"Can post embeds in this channel: Send Messages {send_access}; Embed Links {embed_access}",
            f"Tracked posts for automatic refresh: {tracked['count'] if tracked else 0}",
        ]
        checks.append("Role-based lists include only Discord roles with Display role members separately enabled.")
        embed = discord.Embed(title="Staff-list setup check", description="\n".join(checks), color=0x5865f2)
        await interaction.response.send_message(embed=embed, ephemeral=True)

class StaffListGroup(app_commands.Group):
    def __init__(self,bot): super().__init__(name='stafflist',description='Post, inspect, or configure staff lists');self.bot=bot
    @app_commands.command(name='rewards',description='Post the staff tier list')
    async def rewards(self, interaction:discord.Interaction): await self.bot.get_cog('StaffDirectory').post(interaction,'rewards')
    @app_commands.command(name='roles',description='Post a list grouped by displayed roles')
    async def roles(self, interaction:discord.Interaction): await self.bot.get_cog('StaffDirectory').post(interaction,'roles')
    @app_commands.command(name='preview',description='Privately preview a staff list without posting it')
    @app_commands.choices(kind=[
        app_commands.Choice(name='Rewards tiers', value='rewards'),
        app_commands.Choice(name='Displayed roles', value='roles'),
    ])
    async def preview(self, interaction: discord.Interaction, kind: app_commands.Choice[str]):
        await self.bot.get_cog('StaffDirectory').preview(interaction, kind.value)

    @app_commands.command(name='status',description='Check staff-list configuration and posting access')
    async def status(self, interaction:discord.Interaction): await self.bot.get_cog('StaffDirectory').status(interaction)
    @app_commands.command(name='config',description='Set the minimum role for the role-based staff list')
    async def config(self, interaction:discord.Interaction, starting_role:discord.Role):
        guild=interaction.guild
        if guild is None or not isinstance(interaction.user,discord.Member): return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(guild.id))
        if tier(interaction.user,cfg) not in ('manager','admin'): return await interaction.response.send_message('Only Manager+ can configure staff lists.',ephemeral=True)
        cfg['stafflist']['starting_role_id']=str(starting_role.id)
        await save_config(self.bot.db,str(guild.id),cfg)
        await interaction.response.send_message(f'Starting role set to {starting_role.mention}. The role-based list includes only separately displayed roles at or above it; enable “Display role members separately” in Server Settings → Roles for roles that should appear.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

async def setup(bot):
    """Load the directory as a managed extension so it can be safely reloaded."""
    await bot.add_cog(StaffDirectory(bot))
