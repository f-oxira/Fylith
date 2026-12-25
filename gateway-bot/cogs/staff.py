"""Staff help, activity leaderboards and manual weekly resets."""
from __future__ import annotations
import asyncio
import discord
from discord import app_commands
from core.checks import is_owner_or_admin, member_has_any_role, is_manager_plus, is_high_staff_plus
from core.config_store import load_config


def tier(member, cfg):
    if is_owner_or_admin(member.guild, member):
        return 'admin'
    roles = cfg['roles']
    if is_manager_plus(member, cfg):
        return 'manager'
    if is_high_staff_plus(member, cfg):
        return 'high'
    if member_has_any_role(member, roles['staff_team_role_ids']):
        return 'staff'
    return None


def staff_list_tier(member, cfg, guild):
    """Classify only by configured roles actually held, not unrelated high roles."""
    held = {str(role.id) for role in getattr(member, 'roles', ())}
    everyone = str(guild.id)
    for key, label in [('manager_role_ids','Manager+'), ('high_staff_role_ids','High Staff'), ('staff_team_role_ids','Staff')]:
        configured = {str(rid) for rid in cfg['roles'].get(key, ()) if str(rid) != everyone}
        if held & configured:
            return label
    return None


class Leaderboard(app_commands.Group):
    async def show(self, interaction, period, metric='combined'):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message('This command is for server members.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if tier(interaction.user, cfg) not in ('admin', 'manager'):
            return await interaction.response.send_message('Only Manager+ and administrators can view the leaderboard.', ephemeral=True)
        await interaction.response.defer(thinking=True)
        try:
            if not guild.chunked:
                await guild.chunk(cache=True)
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            return await interaction.followup.send('Could not verify current staff roles. Check the Server Members intent and try again.', ephemeral=True)
        rows = await self.bot.db.staff_activity(str(guild.id), str(self.bot.user.id))
        rows = [r for r in rows if (member := guild.get_member(int(r['user_id']))) is not None
                and not member.bot and staff_list_tier(member, cfg, guild) is not None]
        t, g = f'{period}_tickets', f'{period}_giveaways'
        rows = [r for r in rows if (r[t] if metric=='tickets' else r[g] if metric=='giveaways' else r[t]+r[g])]
        rows.sort(key=lambda r: (-(r[t] if metric=='tickets' else r[g] if metric=='giveaways' else r[t]+r[g]), -r[t], -r[g], r['user_id']))
        lines = [f"{ {1: '🥇', 2: '🥈', 3: '🥉'}.get(i, str(i) + '.')} <@{r['user_id']}>\n" + (f"🎫 {r[t]}" if metric=='tickets' else f"🎁 {r[g]}" if metric=='giveaways' else f"🎫 {r[t]}\n🎁 {r[g]}") for i, r in enumerate(rows[:20], 1)]
        embed = discord.Embed(title=('Weekly' if period == 'weekly' else 'All-time') + ' staff leaderboard · ' + metric.title(), description='\n\n'.join(lines) or 'No activity recorded for this period.', color=0x5865f2)
        embed.set_footer(text=('Ranked by ' + ('tickets closed' if metric=='tickets' else 'giveaways hosted' if metric=='giveaways' else 'tickets closed + giveaways hosted') + '. Weekly resets are manual.') + (f' Showing 20 of {len(rows)}.' if len(rows) > 20 else ''))
        await interaction.followup.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='weekly', description='Show this week’s staff leaderboard')
    @app_commands.choices(metric=[app_commands.Choice(name='Combined',value='combined'),app_commands.Choice(name='Tickets closed',value='tickets'),app_commands.Choice(name='Giveaways hosted',value='giveaways')])
    async def weekly(self, interaction: discord.Interaction, metric: app_commands.Choice[str] = None):
        await self.show(interaction, 'weekly', metric.value if metric else 'combined')

    @app_commands.command(name='total', description='Show the all-time staff leaderboard')
    @app_commands.choices(metric=[app_commands.Choice(name='Combined',value='combined'),app_commands.Choice(name='Tickets closed',value='tickets'),app_commands.Choice(name='Giveaways hosted',value='giveaways')])
    async def total(self, interaction: discord.Interaction, metric: app_commands.Choice[str] = None):
        await self.show(interaction, 'total', metric.value if metric else 'combined')
    @app_commands.command(name='tickets',description='Ticket-only staff leaderboard')
    @app_commands.choices(period=[app_commands.Choice(name='Weekly',value='weekly'),app_commands.Choice(name='All-time',value='total')])
    async def tickets(self,interaction:discord.Interaction,period:app_commands.Choice[str]):
        await self.show(interaction,period.value,'tickets')

    @app_commands.command(name='gw',description='Giveaway-only staff leaderboard')
    @app_commands.choices(period=[app_commands.Choice(name='Weekly',value='weekly'),app_commands.Choice(name='All-time',value='total')])
    async def gw(self,interaction:discord.Interaction,period:app_commands.Choice[str]):
        await self.show(interaction,period.value,'giveaways')


class StaffGroup(app_commands.Group):
    lb = Leaderboard(name='lb', description='Staff activity leaderboards')

    def __init__(self, bot):
        super().__init__(name='staff', description='Staff assistance and leaderboards')
        self.bot = bot
        self.get_command('lb').bot = bot

    @app_commands.command(name='train',description='Open your private staff training panel')
    async def train(self,interaction:discord.Interaction):
        from cogs.staff_training import show_staff_resource
        await show_staff_resource(self.bot,interaction,'train')

    @app_commands.command(name='notebook',description='Find your private staff notebook')
    async def notebook(self,interaction:discord.Interaction):
        from cogs.staff_training import show_staff_resource
        await show_staff_resource(self.bot,interaction,'notebook')

    @app_commands.command(name='guide',description='View your role-specific staff guide')
    async def guide(self,interaction:discord.Interaction):
        from cogs.staff_training import show_staff_resource
        await show_staff_resource(self.bot,interaction,'guide')

    @app_commands.command(name='rules',description='View your staff rules')
    async def rules(self,interaction:discord.Interaction):
        from cogs.staff_training import show_staff_resource
        await show_staff_resource(self.bot,interaction,'rules')

    @app_commands.command(name='progress',description='View your own onboarding progress')
    async def progress(self,interaction:discord.Interaction):
        from cogs.staff_training import show_staff_resource
        await show_staff_resource(self.bot,interaction,'progress')

    @app_commands.command(name='help', description='Show instructions for your highest staff role')
    async def help(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message('This command is for server members.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        level = tier(interaction.user, cfg)
        if level is None:
            return await interaction.response.send_message('You need a configured Staff, High Staff or Manager role to use staff help.', ephemeral=True)
        embed = discord.Embed(title=f'Staff help · { {"staff":"Staff", "high":"High Staff", "manager":"Manager+", "admin":"Administrator / owner / operator"}[level]}', color=0x5865f2,description='Commands are checked by the bot when used. Discord channel and Integrations permissions still apply.')
        embed.add_field(name='Onboarding & training',value='After onboarding, use `/staff train`, `/staff notebook`, `/staff guide`, `/staff rules` and `/staff progress`. Resources are role-specific and shown privately. Manager+ can privately inspect active member progress with `/onboarding queue`. Use `/staffstatsme` for your own activity.',inline=False)
        embed.add_field(name='Moderation',value='Access is configured separately for each command. Use `/mute`, `/unmute`, `/warn`, `/kick`, `/ban` and `/purge`, or dot commands such as `.mute @user 1h reason`. Discord hierarchy and bot permissions apply. Discord does not permit timing out administrators. `/strikes mine` privately shows your own balance and recent strike history; Manager+ retains separate audit commands. `/modcase` privately inspects cases; The configured Manager role, server owner, and Discord administrators can inspect moderation-configuration changes with `/modconfig history`.',inline=False)
        embed.add_field(name='Tickets',value='Members can privately find their own tickets with `/ticket mine`; a ticket link does not grant channel access. Authorised staff can use `/ticket claim`, `/ticket unclaim`, `/ticket history`, `/closerequest`, `/ticket cancel-close` and `/close` inside a ticket. Only the claimant or Manager+ can unclaim. The ticket opener can confirm a close request with **Close my ticket**; otherwise it closes automatically after 24 hours unless staff cancel it. Manager+ can privately search a member’s ticket history with `/ticket search`, check unclaimed general-support requests with `/ticket unclaimed`, and triage inactive general support with `/ticket stale` (staff reports and winner tickets are excluded). `/tickets move` and `/tickets moveany` depend on ticket access.',inline=False)
        embed.add_field(name='Giveaways',value='`/gw active` privately lists current giveaways. Giveaway creators and Manager+ can inspect completed entries privately with `/gw history` (host filter optional; entrant/winner IDs are omitted). `/gw create` requires a configured giveaway creator/manager role or Manager+. Use `start_after` to schedule. The host or Manager+ can preview changes with `/gw edit`; `/gw scheduled` lists or cancels pending schedules. End and reroll have separate configured roles.',inline=False)
        embed.add_field(name='Your LOA',value='Staff can apply from the LOA panel button or `/loa apply`, then use `/loa status`, `/loa history`, `/loa view` and `/loa request` for their own applications. `/loa status` shows the latest recorded decision (pending, approved, denied or cancelled). Dates and reasons are private. The ` [LOA]` nickname suffix is added as soon as an LOA is accepted and removed after it ends; the configured LOA role is added on the start date (UTC) and removed after the end date. Managers can end an active LOA early with `/loa end`. Pending extensions use a separate role and ` [PENDING]` nickname until a decision; after the original end date the normal LOA role is removed. Early endings and duration expiry are posted to the staff LOA board after cleanup is checked.',inline=False)
        embed.add_field(name='Staff application review',value='Authorised reviewers and Manager+ can use `/applications history` for a private, metadata-only list of recent completed applications; choose Accepted, Denied or Departed to filter. Applicant answers are not shown.',inline=False)
        if level in ('high','manager','admin'):
            embed.add_field(name='High Staff+',value='Manage ticket/giveaway blacklists. Reopen supported closed tickets with `/ticket reopen`; Manager+ can also use `/reopen ticket` by ID. A missing channel is recreated in the configured manager-only category; confidential staff reports require Manager+. Winner tickets preserve their host/High Staff+ access rules.',inline=False)
        if level in ('manager','admin'):
            embed.add_field(name='Manager+ · ticket setup',value='`/ticket panel`, `/ticket question-set`, `/ticket question-list` and `/ticket question-remove` configure forms. The question buttons in `/config tickets` require the exact configured Manager role or Discord admin/owner. Use the current panel message ID for slash commands. `/ticket controls` and `/tickets category` manage controls and destinations.',inline=False)
            embed.add_field(name='Manager+ · community & activity',value='Use `/staff lb weekly|total`, `/staff lb tickets|gw`, `/staffstats`, `/weekly reset`, `/stafflist status`, `/stafflist preview`, `/stafflist rewards` and `/stafflist roles`. `/stafflist preview` privately checks a generated list without posting it; `/stafflist status` checks role setup, member-cache intent and posting permissions. Review pending items with `/suggestions queue`, then use `/suggestions status`; `/config` requires the exact configured Manager role or Discord admin/owner. Activity changes use `/admin` and require a configured admin log.',inline=False)
            embed.add_field(name='Manager+ · alerts and roles',value='`/health manager-channel` sets a private warning channel. Manager+ can inspect pending strike appeals with `/private-strikes queue` before opening details with `appeal-info` and deciding with `decide`. `/reactionrole panel|add|remove|list` configures reaction roles; Discord Manage Roles and hierarchy also apply. Permission-granting roles require Discord Administrator and explicit confirmation; sensitive administrative roles are blocked.',inline=False)
            embed.add_field(name='LOA review privacy',value='Only Manager+ and Discord administrators can view or review another member’s LOA. Operator status or the bot’s lower Admin staff tier alone does not grant access. Managers set it up with `/loa review-channel`, `/loa decision-channel` (staff-visible LOA board), `/loa panel`, `/loa role` and `/loa pending-role`. New review messages have Accept/Deny buttons (or use `/loa review` / `/loa extend-review`); deciding updates the review message, the applicant’s status and the staff LOA board (without the private reason or reviewer comment). Check automation problems with `/loa automation` and `/loa resolve-automation`; `/loa overlaps` privately identifies concurrent approved-leave dates without exposing reasons. `/loa user reset` and `/loa reset all` permanently delete matching server LOA history after private confirmation and a backup; old Discord posts remain.',inline=False)
        if level=='admin':
            embed.add_field(name='Owner and operator controls',value='Only the owner or an operator may set up `/adminlog`. Operators use `/su` for private controls; `.su` remains a prefix command whose server message is visible.',inline=False)
        embed.set_footer(text='Discord may hide commands based on Integrations permissions. Server-side checks still apply.')
        await interaction.response.send_message(embed=embed, ephemeral=True)


class WeeklyGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='weekly', description='Manage the weekly staff activity period')
        self.bot = bot

    @app_commands.command(name='reset', description='Reset weekly staff activity (Manager+)')
    async def reset(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message('This command is for server members.', ephemeral=True)
        cfg = await load_config(self.bot.db, str(guild.id))
        if tier(interaction.user, cfg) not in ('admin', 'manager'):
            return await interaction.response.send_message('Only Manager+ and administrators can reset weekly activity.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.bot.db.reset_staff_weekly(str(guild.id))
        await self.bot.log_event(guild, 'config_changed', f'Weekly staff activity manually reset by {interaction.user.mention} ({interaction.user.id}). All-time totals are unchanged.')
        await interaction.followup.send('Weekly staff activity reset. All-time totals are unchanged. Run this again whenever you want to begin a new week.', ephemeral=True)
