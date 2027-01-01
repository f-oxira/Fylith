"""Discord bot entry point; runtime data is stored locally."""
from __future__ import annotations

import logging
import os
import sys
import time

from pathlib import Path
import discord
from discord.ext import commands
from dotenv import load_dotenv

from cogs.configuration import ConfigDashboard
from cogs.giveaways import GiveawayGroup, Giveaways
from cogs.tickets import TicketGroup, ReopenGroup, Tickets, request_ticket_close
from core.database import Database
from core.logging import LogService
from core.storage import LocalStorage
from core.interaction_errors import report_interaction_error
from core.runtime_control import RuntimeControl, GuardedTree
from core.checks import is_operator

load_dotenv()

from cogs.operator_monitor import buffer as operator_log_buffer
if operator_log_buffer not in logging.getLogger().handlers:
    logging.getLogger().addHandler(operator_log_buffer)
log = logging.getLogger("bot")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.reactions = True


# --------------------------------------------------------------------------- #
# Bot
# --------------------------------------------------------------------------- #
class Bot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=commands.when_mentioned_or('!', '.'),
            intents=intents,
            help_command=None,
            tree_cls=GuardedTree,
        )
        configured_data_dir = Path(os.getenv("DATA_DIR", "data"))
        data_dir = str(configured_data_dir if configured_data_dir.is_absolute() else Path(__file__).resolve().parent / configured_data_dir)
        self.data_dir = data_dir
        self.runtime = RuntimeControl(data_dir)
        self.runtime.load()
        self.db = Database(os.path.join(data_dir, "bot.sqlite3"))
        self.storage = LocalStorage(local_dir=data_dir)
        self._synced_guild_ids = set()
        self._global_commands_synced = False
        self.operator_start = time.monotonic()

    # ------------------------------------------------------------------ #
    async def setup_hook(self) -> None:
        await self.storage.init()
        await self.db.init()
        # A successful exec inherits this one-use marker. The audit is only
        # completed once Discord actually emits on_ready.
        pending_restart=os.environ.pop('SU_PENDING_RESTART_ID',None)
        self._restart_audit_id=int(pending_restart) if pending_restart and pending_restart.isdigit() else None

        # 2. Cogs
        await self.add_cog(LogService(self))
        await self.add_cog(Tickets(self))
        await self.add_cog(Giveaways(self))
        from cogs.moderation import Moderation, ModerationConfig
        await self.add_cog(Moderation(self))
        self.tree.add_command(ModerationConfig(self))
        from cogs.events import Events, EventGroup, EventView
        from cogs.strikes import Strikes, StrikeCommands, StrikeGroup
        await self.add_cog(Events(self))
        await self.add_cog(Strikes(self))
        await self.add_cog(StrikeCommands(self))
        self.tree.add_command(EventGroup(self))
        self.tree.add_command(StrikeGroup(self))
        from cogs.private_strikes import PrivateStrikeService, PrivateStrikeGroup
        await self.add_cog(PrivateStrikeService(self))
        self.tree.add_command(PrivateStrikeGroup(self))
        from cogs.ticket_assistance import TicketAssistance, TicketAssistanceGroup
        await self.add_cog(TicketAssistance(self))
        self.tree.add_command(TicketAssistanceGroup(self))
        from cogs.winner_deadlines import WinnerDeadlines, WinnerDeadlineGroup
        await self.add_cog(WinnerDeadlines(self))
        self.tree.add_command(WinnerDeadlineGroup(self))
        from cogs.active_winner_role import ActiveWinnerRole, ActiveWinnerRoleGroup
        await self.add_cog(ActiveWinnerRole(self))
        self.tree.add_command(ActiveWinnerRoleGroup(self))
        from cogs.staff_onboarding import StaffOnboarding
        from cogs.staff_onboarding_commands import StaffOnboardingGroup
        await self.add_cog(StaffOnboarding(self))
        self.tree.add_command(StaffOnboardingGroup(self))
        # Alias preserves existing persistent components and legacy commands.
        self.tree.add_command(StaffOnboardingGroup(self,name='onboarding'))
        # Native staff applications are closed by default; Manager+ may open
        # submissions at any time and post/repost panels as needed.
        from cogs.applications import Applications, ApplicationsGroup
        await self.add_cog(Applications(self))
        self.tree.add_command(ApplicationsGroup(self))
        from cogs.test_tickets import TestTickets, TestTicketsGroup, TestPanelView
        await self.add_cog(TestTickets(self))
        self.tree.add_command(TestTicketsGroup(self))
        self.add_view(TestPanelView(self))
        # Disabled by default; a manager must explicitly configure and confirm
        # this after testing. Only newly enrolled channels are considered.
        from cogs.category_refresh import CategoryRefreshCog, CategoryRefreshGroup
        await self.add_cog(CategoryRefreshCog(self))
        self.tree.add_command(CategoryRefreshGroup(self))
        from cogs.announcements import AnnounceGroup
        self.tree.add_command(AnnounceGroup(self))
        from cogs.ping_protection import PingProtectionGroup, PingProtectionService
        self.tree.add_command(PingProtectionGroup(self))
        await self.add_cog(PingProtectionService(self))
        self.add_view(EventView(self))
        await self.add_cog(ConfigDashboard(self))
        from cogs.suggestions import Suggestions, SuggestionGroup, SuggestionVoteView, SuggestionReviewView
        await self.add_cog(Suggestions(self))
        self.tree.add_command(SuggestionGroup(self))
        from cogs.reaction_roles import ReactionRoles, ReactionRoleGroup
        await self.add_cog(ReactionRoles(self))
        self.tree.add_command(ReactionRoleGroup(self))
        from cogs.health_monitor import HealthMonitor, HealthGroup
        await self.add_cog(HealthMonitor(self))
        self.tree.add_command(HealthGroup(self))
        from cogs.loa import LOAGroup, LOAApplyView
        from cogs.loa_effects import LOAEffects
        await self.add_cog(LOAEffects(self))
        loa_group=LOAGroup(self)
        self.tree.add_command(loa_group)
        self.add_view(LOAApplyView(self))
        await loa_group.restore_review_views()
        await loa_group.restore_public_list_views()

        async def on_app_command_error(interaction, error):
            if getattr(getattr(interaction,'command',None),'name',None)=='su':
                from cogs.operator_dashboard import ephemeral_error
                log.error('Super User interaction failed',exc_info=(type(error),error,error.__traceback__))
                return await ephemeral_error(interaction,'Super User error','The action failed. Check the bot console.')
            await report_interaction_error(interaction, error)
        self.tree.on_error = on_app_command_error

        @discord.app_commands.command(name="closerequest", description="Request closure of this ticket")
        async def closerequest(interaction: discord.Interaction):
            await request_ticket_close(self, interaction)
        self.tree.add_command(closerequest)

        @discord.app_commands.command(name='su', description='Open private super-user controls (operators only)')
        @discord.app_commands.describe(control='Optional control and arguments, e.g. status or blacklist tickets list')
        async def su(interaction: discord.Interaction, control: str = 'dashboard'):
            # A slash interaction can be ephemeral; reuse the audited prefix
            # dispatcher without sending anything to the channel or a DM.
            from types import SimpleNamespace
            await interaction.response.defer(ephemeral=True,thinking=True)
            message=SimpleNamespace(author=interaction.user,guild=interaction.guild,channel=interaction.channel,content='.su '+control.strip(),su_interaction=interaction,sent=False)
            await self.on_message(message)
        self.tree.add_command(su)

        # 3. Slash command groups
        tickets_cog = self.get_cog("Tickets")
        giveaways_cog = self.get_cog("Giveaways")
        config_cog = self.get_cog("ConfigDashboard")
        self.tree.add_command(TicketGroup(name="ticket", description="Manage tickets", cog=tickets_cog))
        self.tree.add_command(ReopenGroup(tickets_cog))
        self.tree.add_command(GiveawayGroup(name="gw", description="Giveaway management", cog=giveaways_cog))
        self.tree.add_command(config_cog.ConfigGroup(config_cog))
        from cogs.staff import StaffGroup, WeeklyGroup
        from cogs.notebook_commands import NotebookGroup
        from cogs.ticket_ping import TicketPing
        await self.add_cog(TicketPing(self))
        from cogs.ticket_categories import TicketCategoriesGroup
        from cogs.handover import Handover, HandoverGroup, HandoverConfigGroup
        await self.load_extension("cogs.staff_directory")
        handover_cog = Handover(self)
        await self.add_cog(handover_cog)
        self.tree.add_command(HandoverGroup(handover_cog))
        self.tree.add_command(HandoverConfigGroup(self))
        self.tree.add_command(TicketCategoriesGroup(self))
        self.tree.add_command(StaffGroup(self))
        self.tree.add_command(WeeklyGroup(self))
        self.tree.add_command(NotebookGroup(self))
        from cogs.fylith import FylithGroup
        self.tree.add_command(FylithGroup(self))

        # Optional Gemini AI features run inside this same Gateway process and
        # reuse the main bot token; no second Discord client is started.
        if os.getenv("GEMINI_API_KEY", "").strip():
            os.environ.setdefault("AI_DB_PATH", os.path.join(self.data_dir, "ai.sqlite3"))
            os.environ.setdefault("AI_BACKUP_DIR", os.path.join(self.data_dir, "ai-backups"))
            os.environ.setdefault("AI_WORKSPACE_ROOT", os.path.join(self.data_dir, "ai-workspaces"))
            await self.load_extension("cogs.ai")


        # Register persistent panel components and global commands.
        from cogs.tickets import PanelView, OpenTicketView, ClosedTicketView, CloseRequestView, LegacyTranscriptView
        self.add_view(OpenTicketView(self))
        self.add_view(CloseRequestView(self))
        from cogs.giveaways import GiveawayEntryView
        self.add_view(GiveawayEntryView(self))
        self.add_view(SuggestionVoteView(self))
        self.add_view(SuggestionReviewView(self))
        self.add_view(ClosedTicketView(self))
        self.add_view(LegacyTranscriptView())
        self.add_view(PanelView("general", self))
        self.add_view(PanelView("staff_report", self))
        await self.sync_global_commands()

        # 5. Periodic Drive sync + panels
        await self.refresh_panels()

    async def log_event(self, *args, **kwargs):
        return await self.get_cog("LogService").log_event(*args, **kwargs)

    async def handle_ticket_open(self, *args, **kwargs):
        return await self.get_cog("Tickets").handle_ticket_open(*args, **kwargs)

    # ------------------------------------------------------------------ #
    async def refresh_panels(self, guild_id: int | None = None) -> None:
        cog = self.get_cog("Tickets")
        if cog is not None:
            await cog.refresh_panels(guild_id)

    # ------------------------------------------------------------------ #
    async def on_ready(self) -> None:
        restart_id=getattr(self,'_restart_audit_id',None)
        if restart_id is not None:
            await self.db.execute_changed("UPDATE su_audit SET result='completed' WHERE id=? AND action='restart' AND result='started'",(restart_id,))
            self._restart_audit_id=None
        log.info(
            "Ready: %s (id %s) | guilds: %d | local storage: %s",
            self.user, self.user.id, len(self.guilds),
            str(self.storage.local_dir),
        )
        if not getattr(self, '_global_commands_synced', False):
            await self.sync_global_commands()
        for guild in self.guilds:
            if guild.id not in self._synced_guild_ids:
                await self.sync_guild_commands(guild)
        if not getattr(self,'_close_request_buttons_restored',False):
            self._close_request_buttons_restored=True
            tickets_cog=getattr(self,'get_cog',lambda _name:None)('Tickets')
            if tickets_cog is not None:
                await tickets_cog.restore_close_request_buttons()
        if not getattr(self,'_loa_recovery_done',False) and not getattr(getattr(self,'runtime',None),'emergency',False):
            self._loa_recovery_done=True
            effects=getattr(self,'get_cog',lambda _name:None)('LOAEffects')
            if effects is not None:
                await effects.reconcile(recover=True)
                log.info('Recovered open LOA state from the database after startup/update.')
        await self.refresh_panels()

    async def sync_global_commands(self):
        """Sync global commands without preventing Gateway startup on an API hiccup."""
        try:
            synced = await self.tree.sync()
        except discord.HTTPException:
            self._global_commands_synced = False
            log.exception(
                'Could not register global application commands; check the applications.commands scope and retry on reconnect.'
            )
            return None
        self._global_commands_synced = True
        log.info('Synced %d global application commands; Discord may take time to update clients.', len(synced))
        return synced

    async def sync_guild_commands(self, guild: discord.Guild):
        try:
            # Keep only the three server-specific administration groups.
            # Clear earlier guild copies of global feature commands so Discord
            # does not show duplicate reactionrole, health or ticket entries.
            from cogs.admin_activity import AdminGroup
            from cogs.staff_directory import StaffListGroup
            from cogs.admin_log import AdminLogGroup
            self.tree.clear_commands(guild=guild)
            self.tree.add_command(AdminGroup(self), guild=guild)
            self.tree.add_command(StaffListGroup(self), guild=guild)
            self.tree.add_command(AdminLogGroup(self), guild=guild)
            await self.tree.sync(guild=guild)
            self._synced_guild_ids.add(guild.id)
            log.info('Registered server-specific admin commands for %s (%s).', guild.name, guild.id)
            return True
        except discord.HTTPException:
            log.exception('Could not register admin commands in %s; check applications.commands scope', guild.id)
            return False

    async def on_message(self, message):
        if message.author.bot:
            return
        content = message.content.strip()
        if content == '.su' or content.startswith('.su '):
            try:
                if not is_operator(message.author):
                    from cogs.operator_view import su_reply
                    await su_reply(message,'You are not authorised to use this command.')
                    return
                args = content.lower().split()[1:]
                if len(args)==1 and args[0] in ('dashboard','status','servers','diagnostics','audit','logs','version','cogs','tasks','db','uptime','commands','reload'):
                    from cogs.operator_dashboard import open_dashboard
                    aliases={'db':'database','uptime':'status','reload':'cogs'}
                    await open_dashboard(self,message,aliases.get(args[0],args[0]))
                elif args and args[0] == 'health':
                    from cogs.health_monitor import operator_command
                    await operator_command(self,message,args[1:])
                elif args and args[0] == 'blacklist':
                    from cogs.operator_blacklist import run
                    await run(self,message,content.split()[2:])
                elif args == ['ping']:
                    from cogs.operator_dashboard import open_dashboard
                    await open_dashboard(self,message,'ping')
                elif args and args[0] == 'ping':
                    from cogs.ticket_ping import operator_command
                    await operator_command(self,message,content.split()[2:])
                elif args and args[0] == 'admin':
                    from cogs.operator_admin import adjust
                    await adjust(self, message, args)
                elif args == ['help'] or not args:
                    from cogs.operator_dashboard import audit
                    await audit(self,message.author.id,'help','viewed')
                    from cogs.operator_view import show_help
                    await show_help(message)
                elif args in (['maintenance'], ['maintenance','on'], ['maintenance','off']):
                    from cogs.operator_dashboard import open_dashboard
                    desired = (args[1] == 'on') if len(args) == 2 else None
                    await open_dashboard(self,message,'maintenance',desired)
                elif args in (['emergencylock'],['emergencyunlock']):
                    from cogs.operator_audit import begin, finish
                    from cogs.operator_view import su_reply
                    action=args[0]; enabled=action=='emergencylock'
                    try:
                        audit_id=await begin(self,message.author.id,action)
                        self.runtime.set('emergency',enabled)
                        await finish(self,audit_id,'completed')
                    except Exception:
                        log.exception('Emergency control failed')
                        return await su_reply(message,'Emergency action failed or its audit could not be completed. Check runtime state and the bot console.')
                    await su_reply(message,('Emergency lockdown enabled; public interactions and scheduled workers are paused.' if enabled else 'Emergency lockdown disabled.' + (' Maintenance remains active.' if self.runtime.maintenance else '')))
                elif args == ['shutdown']:
                    from cogs.operator_audit import begin
                    audit_id=await begin(self,message.author.id,'shutdown')
                    from cogs.operator_view import su_reply
                    await su_reply(message,'Shutting down. Restart the bot manually when ready.')
                    await self.close()
                    if getattr(self.db,'path',None):
                        from cogs.operator_audit import finish_after_close
                        finish_after_close(self.db.path,audit_id,'completed')
                elif args == ['restart']:
                    from cogs.operator_audit import begin
                    audit_id=await begin(self,message.author.id,'restart')
                    from cogs.operator_view import su_reply
                    await su_reply(message,'Restarting the bot process now.')
                    await self.close()
                    try:
                        os.environ['SU_PENDING_RESTART_ID']=str(audit_id)
                        os.execv(sys.executable,[sys.executable]+sys.argv)
                        os.environ.pop('SU_PENDING_RESTART_ID',None)  # execv never returns in production
                    except OSError:
                        os.environ.pop('SU_PENDING_RESTART_ID',None)
                        log.exception('Process restart failed; start bot manually')
                        if getattr(self.db,'path',None):
                            from cogs.operator_audit import finish_after_close
                            finish_after_close(self.db.path,audit_id,'failed')
                else:
                    from cogs.operator_view import su_reply
                    await su_reply(message,'Unknown control.')
                return
            except Exception:
                log.exception('Super User command dispatch failed')
                from cogs.operator_view import su_reply
                await su_reply(message,'The command failed or its audit could not be completed. Check the bot console and verify the state before retrying.')
            return
        if self.runtime.blocked(message.author):
            return
        await self.process_commands(message)

    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self.sync_guild_commands(guild)
        await self.refresh_panels(guild.id)

    async def on_error(self, event_method, *args, **kwargs) -> None:
        log.exception("Error in event %s", event_method, exc_info=kwargs.get("exc_info"))

    # ------------------------------------------------------------------ #
    async def close(self) -> None:
        try:
            await self.storage.sync_database(force=True)
            await self.db.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("Shutdown cleanup failed: %s", exc)
        await super().close()


bot = Bot()


if __name__ == "__main__":
    from core.console_logging import configure_console_logging
    configure_console_logging()
    token = os.getenv("DISCORD_BOT_TOKEN")
    if not token:
        sys.exit("DISCORD_BOT_TOKEN is not set — copy .env.example to .env and fill in the values.")
    # Do not let discord.py install its own synchronous console handler.
    bot.run(token, log_handler=None)
