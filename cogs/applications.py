"""Private staff applications: panel, forms, review, decisions, and role reconciliation."""
from __future__ import annotations

import asyncio
import json
import logging

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from cogs.tickets import sensitive_manager
from core import applications as apps
from core.branding import EMBED_BRAND_PURPLE
from core.checks import manager_plus_roles, member_has_any_role
from core.config_store import load_config
from core.database import now_epoch
from core.interaction_errors import SafeModal, SafeView
from core.management_checks import _without_everyone, can_read_history

log = logging.getLogger('bot.applications')

MAX_DM_ANSWER = 2000


def _trim(text, limit):
    text = str(text or '')
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + '…'


def _role_mentions(role_ids):
    ids = [str(r) for r in (role_ids or []) if str(r).isdigit()]
    return ', '.join(f'<@&{rid}>' for rid in ids) if ids else 'none'


def _channel_text(channel_id):
    return f'<#{channel_id}>' if channel_id else 'not set'


def _elapsed_text(submitted_at: int | None, *, now: int | None = None) -> str:
    if not submitted_at:
        return 'unknown'
    seconds = max(0, int(now if now is not None else now_epoch()) - int(submitted_at))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    parts = []
    if days:
        parts.append(f'{days}d')
    if hours or days:
        parts.append(f'{hours}h')
    parts.append(f'{minutes}m')
    return ' '.join(parts)



async def is_manager(interaction, db):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    return sensitive_manager(interaction.user, await load_config(db, str(interaction.guild.id)))


def is_reviewer_member(member: discord.Member, settings: dict) -> bool:
    if member.guild_permissions.administrator:
        return True
    reviewer_ids = {str(r) for r in (settings.get('reviewer_role_ids') or [])}
    return bool(reviewer_ids) and member_has_any_role(member, reviewer_ids)


async def can_review(interaction, db):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    settings = await apps.ensure_settings(db, interaction.guild.id)
    # Managers/admins can review as a safety fallback; configured reviewers are the normal path.
    return is_reviewer_member(interaction.user, settings) or sensitive_manager(interaction.user, await load_config(db, str(interaction.guild.id)))


async def safe_review_channel(guild: discord.Guild, channel, cfg, settings: dict) -> bool:
    """Review channel must be private to configured reviewers/managers (admins bypass Discord)."""
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id or guild.me is None:
        return False
    if channel.permissions_for(guild.default_role).view_channel:
        return False
    mine = channel.permissions_for(guild.me)
    if not all(getattr(mine, p, False) for p in ('view_channel', 'send_messages', 'embed_links', 'read_message_history')):
        return False
    if not guild.chunked:
        try:
            await guild.chunk(cache=True)
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            return False
    if not guild.chunked:
        return False
    cfg = _without_everyone(guild, cfg)
    roles = cfg.get('roles', {})
    lower = set(roles.get('staff_team_role_ids', []) + roles.get('high_staff_role_ids', [])) - set(roles.get('manager_role_ids', []))
    managers = {str(r.id) for r in manager_plus_roles(guild, cfg)} - lower
    reviewers = {str(r) for r in (settings.get('reviewer_role_ids') or [])}
    allowed = managers | reviewers
    # Require at least one explicit allowed role; otherwise "private" is meaningless.
    if not allowed:
        return False
    for role in guild.roles:
        if role.id == guild.default_role.id or str(role.id) in allowed or role.permissions.administrator:
            continue
        if channel.permissions_for(role).view_channel:
            return False
    for member in guild.members:
        if member.id in (guild.owner_id, guild.me.id) or member.guild_permissions.administrator:
            continue
        if member_has_any_role(member, allowed):
            continue
        if channel.permissions_for(member).view_channel:
            return False
    return True


def question_answers_text(application: dict, *, include_info_history=True):
    questions = application.get('questions') or []
    answers = application.get('answers') or {}
    lines = []
    for idx, q in enumerate(questions, start=1):
        ans = str(answers.get(str(q.get('id')), '') or '').strip() or '(no answer)'
        lines.append((f"Q{idx}: {q.get('label', 'Question')}", ans))
    if include_info_history:
        history = answers.get('_information') or []
        if isinstance(history, list) and history:
            for i, item in enumerate(history[-5:], start=1):
                if isinstance(item, dict):
                    lines.append((f"Info request {i}", str(item.get('request', ''))[:1000]))
                    lines.append((f"Applicant response {i}", str(item.get('response', ''))[:1000]))
    return lines


def application_embed(application: dict, *, guild: discord.Guild | None = None):
    status = application.get('status', 'unknown')
    colors = {
        'draft': 0x95a5a6,
        'pending': EMBED_BRAND_PURPLE,
        'information_requested': 0x3498db,
        'accepted': 0x2ecc71,
        'denied': 0xe74c3c,
        'departed': 0x7f8c8d,
    }
    embed = discord.Embed(
        title=f"Staff application #{application['id']}",
        description=f"Status: **{status.replace('_', ' ')}**",
        color=colors.get(status, 0x5865f2),
    )
    user_id = application.get('user_id')
    embed.add_field(name='Applicant', value=f"<@{user_id}> (`{user_id}`)", inline=True)
    if application.get('submitted_at'):
        embed.add_field(name='Submitted', value=f"<t:{int(application['submitted_at'])}:F>", inline=True)
        embed.add_field(name='Elapsed', value=_elapsed_text(application['submitted_at']), inline=True)
    if application.get('reviewer_id'):
        embed.add_field(name='Reviewer', value=f"<@{application['reviewer_id']}> (`{application['reviewer_id']}`)", inline=True)
    if application.get('decision_reason'):
        embed.add_field(name='Decision reason', value=_trim(application['decision_reason'], 1024), inline=False)
    if application.get('information_request'):
        embed.add_field(name='Information requested', value=_trim(application['information_request'], 1024), inline=False)
    # answers
    for name, value in question_answers_text(application):
        # embed field limits: name 256, value 1024, 25 fields total
        if len(embed.fields) >= 24:
            embed.add_field(name='More', value='Additional answers omitted from embed; use /applications view.', inline=False)
            break
        embed.add_field(name=_trim(name, 256), value=_trim(value, 1024) or '(empty)', inline=False)
    embed.set_footer(text=f"Application #{application['id']} · private reviewer content")
    return embed


def panel_embed(guild_name: str, instructions: str):
    base = instructions.strip()
    delivery_note = 'Click **Apply**, then press **Continue to questions** in your DMs. Send each answer as a normal DM message; your answers are reviewed privately by authorised staff.'
    desc = f'{base}\n\n{delivery_note}' if base else delivery_note
    embed = discord.Embed(title='Staff applications', description=_trim(desc, 4000), color=0x5865f2)
    embed.set_footer(text=guild_name)
    return embed


def _next_question_index(application: dict) -> int:
    answers = application.get('answers') or {}
    for index, question in enumerate(application.get('questions') or []):
        if str(question.get('id')) not in answers:
            return index
    return len(application.get('questions') or [])


def application_question_embed(application: dict, guild_id: int, user_id: int, question_index: int):
    questions = application.get('questions') or []
    total = len(questions)
    question = questions[question_index]
    required = bool(question.get('required', True))
    limit = min(int(question.get('max_length', 1000) or 1000), MAX_DM_ANSWER)
    embed = discord.Embed(
        title=f"Staff application #{application['id']} · Question {question_index + 1}/{total}",
        description=(str(question.get('label') or 'Question') +
                     '\n\nSend your answer as a normal DM message; you do not need to reply to this embed.' +
                     ('\nThis question is required.' if required else '\nThis question is optional; send `SKIP` to leave it blank.') +
                     f'\nMaximum answer: {limit} characters.'),
        color=0x5865f2,
    )
    embed.set_footer(text=f'staff-app-question:{guild_id}:{application["id"]}:{user_id}:{question_index}')
    return embed


class ApplicationDMContinueView(SafeView):
    """Persistent, owner-only control for completing an application in DMs."""
    def __init__(self, bot, guild_id: int, application_id: int, user_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        self.user_id = int(user_id)
        button = discord.ui.Button(
            label='Continue to questions', style=discord.ButtonStyle.primary,
            custom_id=f'staff-app:dmcontinue:{self.guild_id}:{self.application_id}:{self.user_id}',
        )
        button.callback = self._open
        self.add_item(button)

    async def _open(self, interaction: discord.Interaction):
        if interaction.guild or interaction.user.id != self.user_id:
            return await interaction.response.send_message('This application DM belongs to another applicant.')
        guild = self.bot.get_guild(self.guild_id)
        member = guild.get_member(self.user_id) if guild else None
        if guild and member is None:
            try:member = await guild.fetch_member(self.user_id)
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):member = None
        app = await apps.get_draft(self.bot.db, self.guild_id, self.application_id, self.user_id)
        service = self.bot.get_cog('Applications')
        if not guild or not member or not app or service is None:
            return await interaction.response.send_message('This application draft is unavailable. Use the Apply panel in the server to resume it.')
        sent, result = await service.start_dm_conversation(guild, member, app)
        await interaction.response.send_message(result if not sent else 'Questions have started. Send your answer as a normal DM; no reply is needed.')


class ApplicationDMInfoView(SafeView):
    """Persistent applicant-owned response button delivered in the information-request DM."""
    def __init__(self, bot, guild_id: int, application_id: int, user_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        self.user_id = int(user_id)
        button = discord.ui.Button(
            label='Respond privately', style=discord.ButtonStyle.primary,
            custom_id=f'staff-app:dminfo:{self.guild_id}:{self.application_id}:{self.user_id}',
        )
        button.callback = self._open
        self.add_item(button)

    async def _open(self, interaction: discord.Interaction):
        if interaction.guild or interaction.user.id != self.user_id:
            return await interaction.response.send_message('This application DM belongs to another applicant.')
        app = await apps.get_application(self.bot.db, self.guild_id, self.application_id)
        if not app or str(app.get('user_id')) != str(self.user_id) or app.get('status') != 'information_requested':
            return await interaction.response.send_message('This application is not waiting for your response.')
        await interaction.response.send_modal(ApplicantInfoResponseModal(
            self.bot, self.guild_id, self.application_id, self.user_id,
        ))


class ApplicationApplyView(SafeView):
    def __init__(self, bot, guild_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = int(guild_id)
        btn = discord.ui.Button(label='Apply', style=discord.ButtonStyle.success, custom_id=f'staff-app:apply:{guild_id}')
        btn.callback = self._apply
        self.add_item(btn)

    async def _apply(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message('Applications can only be used in a server.', ephemeral=True)
        if interaction.guild.id != self.guild_id:
            return await interaction.response.send_message('This panel is not for this server.', ephemeral=True)
        settings = await apps.get_settings(self.bot.db, self.guild_id)
        if not settings or not settings.get('enabled') or not interaction.message:
            return await interaction.response.send_message('This panel is not currently active. Please contact a manager.', ephemeral=True)
        if not self.bot.user or interaction.message.author.id != self.bot.user.id:
            return await interaction.response.send_message('This is not an active bot-owned application panel.', ephemeral=True)
        recorded = str(interaction.message.id) == str(settings.get('panel_message_id'))
        if not recorded:
            recorded = bool(await self.bot.db.fetchone(
                "SELECT 1 FROM staff_app_message_intents WHERE guild_id=? AND kind='panel' AND state='sent' AND message_id=?",
                (str(self.guild_id), str(interaction.message.id)),
            ))
        if not recorded:
            return await interaction.response.send_message('This is not an active bot-owned application panel.', ephemeral=True)
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        await service.start_or_resume(interaction)


class ApplicationInfoRequestModal(SafeModal):
    def __init__(self, bot, guild_id: int, application_id: int):
        super().__init__(title=_trim(f'Request info · app #{application_id}', 45))
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        self.note = discord.ui.TextInput(label='Question for applicant', style=discord.TextStyle.paragraph, required=True, max_length=1200)
        self.add_item(self.note)

    async def on_submit(self, interaction: discord.Interaction):
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        await service.handle_request_info(interaction, self.application_id, str(self.note.value or ''))


class ApplicationDecisionModal(SafeModal):
    def __init__(self, bot, guild_id: int, application_id: int, decision: str, *, allow_ephemeral_response: bool = False):
        super().__init__(title=_trim(('Accept' if decision == 'accepted' else 'Deny') + f' application #{application_id}', 45))
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        self.decision = decision
        self.allow_ephemeral_response = bool(allow_ephemeral_response)
        self.reason = discord.ui.TextInput(label='Decision reason', style=discord.TextStyle.paragraph, required=True, max_length=1200)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        await service.handle_decision(
            interaction,
            self.application_id,
            self.decision,
            str(self.reason.value or ''),
            allow_ephemeral_response=self.allow_ephemeral_response,
        )


class ApplicationReviewView(SafeView):
    def __init__(self, bot, guild_id: int, application_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        for label, style, action in (
            ('Accept', discord.ButtonStyle.success, 'accept'),
            ('Deny', discord.ButtonStyle.danger, 'deny'),
            ('Request info', discord.ButtonStyle.secondary, 'info'),
        ):
            btn = discord.ui.Button(label=label, style=style, custom_id=f'staff-app:review:{guild_id}:{application_id}:{action}')
            btn.callback = self._make_callback(action)
            self.add_item(btn)

    def _make_callback(self, action: str):
        async def callback(interaction: discord.Interaction):
            service = self.bot.get_cog('Applications')
            if service is None:
                return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
            if action == 'info':
                if not await service._can_review_interaction(interaction, self.application_id):
                    return await interaction.response.send_message('Only authorised reviewers can use this control.', ephemeral=True)
                return await interaction.response.send_modal(ApplicationInfoRequestModal(self.bot, self.guild_id, self.application_id))
            decision = 'accepted' if action == 'accept' else 'denied'
            if not await service._can_review_interaction(interaction, self.application_id):
                return await interaction.response.send_message('Only authorised reviewers can use this control.', ephemeral=True)
            return await interaction.response.send_modal(ApplicationDecisionModal(self.bot, self.guild_id, self.application_id, decision))
        return callback


class ApplicationCommandReviewView(SafeView):
    """Short-lived controls attached to an ephemeral /applications review response."""
    def __init__(self, bot, guild_id: int, application_id: int):
        super().__init__(timeout=900)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        for label, style, decision in (
            ('Accept', discord.ButtonStyle.success, 'accepted'),
            ('Deny', discord.ButtonStyle.danger, 'denied'),
        ):
            button = discord.ui.Button(label=label, style=style)
            button.callback = self._make_callback(decision)
            self.add_item(button)

    def _make_callback(self, decision: str):
        async def callback(interaction: discord.Interaction):
            service = self.bot.get_cog('Applications')
            if service is None:
                return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
            if not await service._can_review_interaction(interaction, self.application_id, allow_ephemeral_response=True):
                return await interaction.response.send_message('Only authorised reviewers can use these controls in the verified private review channel.', ephemeral=True)
            await interaction.response.send_modal(ApplicationDecisionModal(
                self.bot,
                self.guild_id,
                self.application_id,
                decision,
                allow_ephemeral_response=True,
            ))
        return callback


class ApplicantInfoResponseModal(SafeModal):
    def __init__(self, bot, guild_id: int, application_id: int, user_id: int | None = None):
        super().__init__(title=_trim(f'Application response #{application_id}', 45))
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        self.user_id = int(user_id) if user_id is not None else None
        self.response = discord.ui.TextInput(label='Your response', style=discord.TextStyle.paragraph, required=True, max_length=4000)
        self.add_item(self.response)

    async def on_submit(self, interaction: discord.Interaction):
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=bool(interaction.guild))
        if not interaction.guild:
            if self.user_id is None or interaction.user.id != self.user_id:
                return await interaction.response.send_message('This application response belongs to another applicant.')
            await interaction.response.defer(thinking=True)
            result = await service.handle_info_response_for_member(
                self.guild_id, self.application_id, self.user_id, str(self.response.value or ''),
            )
            return await interaction.followup.send(result)
        await service.handle_info_response(interaction, self.application_id, str(self.response.value or ''))


class ApplicantInfoResponseView(SafeView):
    def __init__(self, bot, guild_id: int, application_id: int, user_id: int):
        super().__init__(timeout=900)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.application_id = int(application_id)
        self.user_id = int(user_id)
        btn = discord.ui.Button(label='Respond to request', style=discord.ButtonStyle.primary)
        btn.callback = self._open
        self.add_item(btn)

    async def _open(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message('This application belongs to someone else.', ephemeral=True)
        app = await apps.get_application(self.bot.db, self.guild_id, self.application_id)
        if not app or app.get('user_id') != str(self.user_id) or app.get('status') != 'information_requested':
            return await interaction.response.send_message('This application is not waiting for your response.', ephemeral=True)
        await interaction.response.send_modal(ApplicantInfoResponseModal(self.bot, self.guild_id, self.application_id))


class Applications(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = bot.db
        self._role_task: asyncio.Task | None = None
        self._panel_locks = {}
        self._delivery_locks = {}
        self._role_locks = {}
        self._dm_locks = {}

    async def _respond(self, interaction: discord.Interaction, message: str, **kwargs):
        kwargs.setdefault('ephemeral', True)
        if interaction.response.is_done():
            return await interaction.followup.send(message, **kwargs)
        return await interaction.response.send_message(message, **kwargs)

    async def cog_load(self):
        # A reloaded cog may have interrupted an idempotent DB-only dispatch.
        await self.db.execute("UPDATE staff_app_onboarding_intents SET state='pending',updated_at=?,last_error='Recovered interrupted idempotent onboarding dispatch' WHERE state='processing'", (now_epoch(),))
        # Register persistent views for configured panels and actionable review messages.
        panel_rows = await self.db.fetchall("SELECT guild_id,message_id FROM staff_app_message_intents WHERE kind='panel' AND state='sent' AND message_id IS NOT NULL")
        registered_panels = {(str(row['guild_id']), str(row['message_id'])) for row in panel_rows}
        # Retain support for panels created before durable panel intents existed.
        legacy_rows = await self.db.fetchall('SELECT guild_id,panel_message_id FROM staff_app_settings WHERE panel_message_id IS NOT NULL')
        for row in legacy_rows:
            registered_panels.add((str(row['guild_id']), str(row['panel_message_id'])))
        for guild_id, message_id in registered_panels:
            try:
                self.bot.add_view(ApplicationApplyView(self.bot, int(guild_id)), message_id=int(message_id))
            except Exception:
                log.exception('Failed to register application panel view for guild %s', guild_id)
        pending = await self.db.fetchall("SELECT guild_id,id,review_message_id FROM staff_applications WHERE status IN ('pending','information_requested') AND review_message_id IS NOT NULL")
        for row in pending:
            try:
                self.bot.add_view(ApplicationReviewView(self.bot, int(row['guild_id']), int(row['id'])), message_id=int(row['review_message_id']))
            except Exception:
                log.exception('Failed to register application review view for application %s', row['id'])
        dm_drafts = await self.db.fetchall("SELECT guild_id,id,user_id FROM staff_applications WHERE status='draft'")
        for row in dm_drafts:
            try:
                self.bot.add_view(ApplicationDMContinueView(self.bot, int(row['guild_id']), int(row['id']), int(row['user_id'])))
            except Exception:
                log.exception('Failed to register application DM form for application %s', row['id'])
        dm_information = await self.db.fetchall("SELECT guild_id,id,user_id FROM staff_applications WHERE status='information_requested'")
        for row in dm_information:
            try:
                self.bot.add_view(ApplicationDMInfoView(self.bot, int(row['guild_id']), int(row['id']), int(row['user_id'])))
            except Exception:
                log.exception('Failed to register application DM response for application %s', row['id'])
        dm_sessions = await self.db.fetchall("SELECT * FROM staff_app_dm_sessions WHERE state IN ('active','processing')")
        for row in dm_sessions:
            app = await apps.get_draft(self.db, row['guild_id'], row['application_id'], row['user_id'])
            if app is None:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='complete',prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=? AND state IN ('active','processing')", (now_epoch(), row['guild_id'], row['application_id']))
                continue
            next_index = _next_question_index(app)
            if row['state'] == 'processing' or next_index != int(row['question_index']) or not row['prompt_message_id']:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='paused',question_index=?,prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=? AND state IN ('active','processing')", (next_index, now_epoch(), row['guild_id'], row['application_id']))
        self._role_task = asyncio.create_task(self._role_worker())

    async def cog_unload(self):
        if self._role_task:
            self._role_task.cancel()
            try:
                await self._role_task
            except asyncio.CancelledError:
                pass

    # ---------------------------- helpers ----------------------------

    async def _safe_review_channel(self, guild: discord.Guild, settings: dict):
        channel_id = settings.get('review_channel_id')
        if not channel_id:
            return None, 'Review channel is not configured.'
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await guild.fetch_channel(int(channel_id))
            except Exception:
                channel = None
        cfg = await load_config(self.db, str(guild.id))
        if not await safe_review_channel(guild, channel, cfg, settings):
            return None, 'The configured review channel is not verifiably private to authorised reviewers/managers, or the bot lacks access.'
        return channel, None

    async def _archive_channel(self, guild: discord.Guild, channel_id, settings):
        if not channel_id:
            return None, 'Archive channel is not configured.'
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await guild.fetch_channel(int(channel_id))
            except Exception:
                channel = None
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            return None, 'Archive channel was not found.'
        cfg = await load_config(self.db, str(guild.id))
        if not await safe_review_channel(guild, channel, cfg, settings):
            return None, 'Archive channel privacy or bot access could not be verified.'
        return channel, None

    async def _deliver_application_dms(self, guild, application_id=None):
        """Claim each notification before sending; never retry ambiguous sends."""
        from core.application_dm_delivery import claim, finish
        query = "SELECT id FROM staff_app_dm_outbox WHERE guild_id=? AND state='pending'"
        args = [str(guild.id)]
        if application_id is not None:
            query += ' AND application_id=?'
            args.append(int(application_id))
        query += ' ORDER BY id LIMIT 25'
        rows = await self.db.fetchall(query, tuple(args))
        for item in rows:
            row = await claim(self.db, guild.id, item['id'])
            if not row:
                continue
            try:
                user = self.bot.get_user(int(row['user_id'])) or await self.bot.fetch_user(int(row['user_id']))
            except Exception:
                await finish(self.db, guild.id, row['id'], 'failed')
                continue
            if row['kind'] == 'submitted':
                title = f"Application #{row['application_id']} submitted"
                text = f'Your staff application in **{guild.name}** was submitted and is pending review.'
            elif row['kind'] == 'information_requested':
                title = f"Application #{row['application_id']} — information requested"
                text = f"A reviewer asked for more information about your application in **{guild.name}**.\n\n{_trim(row['detail'], 1500)}\n\nUse the button below to respond privately."
            else:
                title = f"Application #{row['application_id']} {row['kind']}"
                text = f"Your staff application in **{guild.name}** was **{row['kind']}**.\n\nReason: {_trim(row['detail'], 1500)}"
            view = ApplicationDMInfoView(self.bot, guild.id, row['application_id'], row['user_id']) if row['kind'] == 'information_requested' else None
            try:
                await user.send(embed=discord.Embed(title=title, description=text, color=0x5865f2), view=view, allowed_mentions=discord.AllowedMentions.none())
            except discord.Forbidden:
                await finish(self.db, guild.id, row['id'], 'failed')
            except Exception:
                await finish(self.db, guild.id, row['id'], 'uncertain')
            else:
                await finish(self.db, guild.id, row['id'], 'sent')

    def _config_issues(self, guild: discord.Guild, settings: dict) -> list[str]:
        issues = []
        panel_channel_id = settings.get('panel_channel_id')
        review_channel_id = settings.get('review_channel_id')
        accepted_channel_id = settings.get('accepted_channel_id')
        denied_channel_id = settings.get('denied_channel_id')
        if not panel_channel_id:
            issues.append('Panel channel is not configured.')
        else:
            ch = guild.get_channel(int(panel_channel_id))
            if not isinstance(ch, discord.TextChannel):
                issues.append('Panel channel is missing or not a text channel.')
            elif guild.me:
                p = ch.permissions_for(guild.me)
                for perm in ('view_channel', 'send_messages', 'embed_links'):
                    if not getattr(p, perm, False):
                        issues.append(f'Bot is missing {perm} in the panel channel.')
        # review channel checked more strictly async; here we only do basic checks
        if not review_channel_id:
            issues.append('Review channel is not configured.')
        reviewer_ids=settings.get('reviewer_role_ids') or []
        if not reviewer_ids:
            issues.append('No reviewer roles are configured.')
        for rid in reviewer_ids:
            role=guild.get_role(int(rid))
            if role is None:
                issues.append(f'Configured reviewer role `{rid}` no longer exists.')
            elif role.is_default() or role.managed:
                issues.append(f'Configured reviewer role `{rid}` is not a usable staff role.')
        for label, cid in (('Accepted archive channel', accepted_channel_id), ('Denied archive channel', denied_channel_id)):
            if cid:
                ch = guild.get_channel(int(cid))
                if not isinstance(ch, discord.TextChannel):
                    issues.append(f'{label} is missing or not a text channel.')
                elif guild.me:
                    p = ch.permissions_for(guild.me)
                    for perm in ('view_channel', 'send_messages', 'embed_links'):
                        if not getattr(p, perm, False):
                            issues.append(f'Bot is missing {perm} in {label.lower()}.')
        accepted_role_ids=settings.get('accepted_role_ids') or []
        if accepted_role_ids and guild.me and not guild.me.guild_permissions.manage_roles:
            issues.append('Bot is missing Manage Roles for accepted-role assignments.')
        for rid in accepted_role_ids:
            role = guild.get_role(int(rid))
            if role is None:
                issues.append(f'Configured acceptance role `{rid}` no longer exists.')
            elif guild.me and role >= guild.me.top_role:
                issues.append(f'Bot role hierarchy is too low to assign {role.name}.')
            elif role.managed:
                issues.append(f'Acceptance role {role.name} is managed and cannot be assigned by the bot.')
        return issues

    # ---------------------------- panel / apply ----------------------------

    async def post_panel(self, guild: discord.Guild, channel: discord.TextChannel, actor_id: int):
        settings = await apps.ensure_settings(self.db, guild.id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            return False, 'Choose a text channel in this server.'
        perms = channel.permissions_for(guild.me) if guild.me else None
        if not perms or not (perms.view_channel and perms.send_messages and perms.embed_links):
            return False, 'I need View Channel, Send Messages, and Embed Links in that panel channel.'
        from core.application_delivery import reserve_panel, mark_uncertain, record_panel
        async with self._panel_locks.setdefault(str(guild.id), asyncio.Lock()):
            intent = await reserve_panel(self.db, guild.id, channel.id, actor_id)
            if not intent:
                return False, 'A panel is already configured, settings changed, or a send needs review. No message was posted.'
            # Keep the durable marker in the database, not in applicant-facing UI.
            # Resolution now verifies the bot-owned panel title and its persistent
            # Apply component instead of exposing an internal delivery token.
            embed = panel_embed(guild.name, settings.get('instructions') or '')
            view = ApplicationApplyView(self.bot, guild.id)
            try:
                message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                await mark_uncertain(self.db, guild.id, intent['id'])
                log.exception('Application panel send unconfirmed for guild %s', guild.id)
                return False, 'Panel send unconfirmed. Inspect the channel and use /applications resolve-panel; do not blindly retry.'
            try:
                saved = await record_panel(self.db, guild.id, intent['id'], channel.id, message.id)
            except Exception:
                log.exception('Application panel sent but recording failed for guild %s', guild.id)
                return False, 'Panel was sent but saving failed. Inspect the channel and use /applications resolve-panel.'
            if not saved:
                return False, 'Panel was sent but configuration changed. Inspect the channel and resolve the recorded operation.'
            self.bot.add_view(view, message_id=message.id)
            return True, f'Application panel posted in {channel.mention}. Existing messages were not deleted.'

    def _is_panel_candidate(self, message):
        if not self.bot.user or getattr(getattr(message, 'author', None), 'id', None) != self.bot.user.id:
            return False
        if not any(getattr(embed, 'title', None) == 'Staff applications' for embed in (getattr(message, 'embeds', None) or [])):
            return False
        for row in getattr(message, 'components', None) or []:
            for component in getattr(row, 'children', None) or []:
                if getattr(component, 'custom_id', None) and str(component.custom_id).startswith('staff-app:apply:'):
                    return True
        return False

    async def resolve_panel(self, guild, actor_id, *, message_id=None, confirm_missing=False, confirm_interrupted=False):
        """Reconcile only after a manager explicitly inspects the destination."""
        from core.application_delivery import record_panel, confirm_panel_missing
        if bool(message_id) == bool(confirm_missing):
            return 'Provide a message ID or confirm missing, not both.'
        async with self._panel_locks.setdefault(str(guild.id), asyncio.Lock()):
            intent = await self.db.fetchone("SELECT * FROM staff_app_message_intents WHERE guild_id=? AND kind='panel' AND subject_id='panel' AND state IN ('sending','uncertain')", (str(guild.id),))
            if not intent:
                return 'There is no unresolved panel operation.'
            if intent['state'] == 'sending' and not confirm_interrupted:
                return 'The send may still be running. After stopping all other bot instances and restarting, explicitly confirm the interrupted operation.'
            try:
                channel = await guild.fetch_channel(int(intent['destination_id']))
                if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id or not guild.me:
                    return 'Cannot verify the original channel; nothing changed.'
                permissions = channel.permissions_for(guild.me)
                if not permissions.view_channel or not permissions.read_message_history:
                    return 'I need access to the original channel and its history; nothing changed.'
                if confirm_missing:
                    if intent['message_id']:
                        return 'A message ID is recorded. Inspect that message instead.'
                    async for message in channel.history(limit=None):
                        if self._is_panel_candidate(message):
                            return 'A matching panel exists. Inspect it and provide its message ID.'
                    changed = await confirm_panel_missing(self.db, guild.id, intent['id'], actor_id)
                    return 'After inspection, the missing operation was recorded. A new panel may now be posted.' if changed else 'The operation changed; inspect again.'
                if not str(message_id).isdigit():
                    return 'Provide a numeric message ID.'
                message = await channel.fetch_message(int(message_id))
                if not self._is_panel_candidate(message):
                    return 'That is not the expected bot-owned application panel.'
                if not await record_panel(self.db, guild.id, intent['id'], channel.id, message.id, resolver_id=actor_id):
                    return 'Configuration conflicts with the recorded operation; nothing was replaced.'
                self.bot.add_view(ApplicationApplyView(self.bot, guild.id), message_id=message.id)
                return 'Verified panel recorded without changing or deleting any messages.'
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError, ValueError, TypeError):
                return 'Could not verify the original channel and message history; nothing changed.'

    def _delivery_lock(self, guild_id, application_id, kind):
        return self._delivery_locks.setdefault((str(guild_id), int(application_id), kind), asyncio.Lock())

    async def _post_application_message(self, guild, app, settings, kind, actor_id):
        """Post a private message only after reserving a durable delivery intent."""
        from core.application_delivery import reserve_application_message, record_application_message, mark_uncertain
        async with self._delivery_lock(guild.id, app['id'], kind):
            if kind == 'review':
                channel, err = await self._safe_review_channel(guild, settings)
            else:
                target = settings.get('accepted_channel_id') if app['status'] == 'accepted' else settings.get('denied_channel_id')
                channel, err = await self._archive_channel(guild, target, settings)
            if channel is None:
                return False, err or 'Destination is not available.'
            intent = await reserve_application_message(self.db, guild.id, app['id'], kind, channel.id, actor_id)
            if not intent:
                return False, 'A message is already recorded, the application changed, or a previous send needs manager review.'
            embed = application_embed(app, guild=guild)
            embed.set_footer(text=intent['marker'])
            view = ApplicationReviewView(self.bot, guild.id, int(app['id'])) if kind == 'review' else None
            try:
                message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                await mark_uncertain(self.db, guild.id, intent['id'])
                log.warning('Application %s %s delivery is unconfirmed in guild %s', app['id'], kind, guild.id)
                return False, 'Delivery is unconfirmed. Inspect the destination and resolve the operation; do not retry blindly.'
            try:
                saved = await record_application_message(self.db, guild.id, intent['id'], channel.id, message.id)
            except Exception:
                log.exception('Application %s %s delivery could not be recorded', app['id'], kind)
                return False, 'Message sent but saving was unconfirmed; inspect and resolve the operation.'
            if not saved:
                return False, 'Message sent but configuration changed; inspect and resolve the operation.'
            if view:
                self.bot.add_view(view, message_id=message.id)
            return True, None

    async def resolve_application_message(self, guild, application_id, kind, actor_id, *, message_id=None, confirm_missing=False, confirm_interrupted=False):
        from core.application_delivery import record_application_message, confirm_application_message_missing
        if kind not in ('review', 'archive') or bool(message_id) == bool(confirm_missing):
            return 'Choose review or archive, and provide either a message ID or confirm missing.'
        async with self._delivery_lock(guild.id, application_id, kind):
            intent = await self.db.fetchone("SELECT * FROM staff_app_message_intents WHERE guild_id=? AND kind=? AND subject_id=? AND state IN ('sending','uncertain')", (str(guild.id), kind, str(int(application_id))))
            if not intent:
                return 'There is no unresolved operation of that kind.'
            if intent['state'] == 'sending' and not confirm_interrupted:
                return 'The send may still be running. After stopping all other bot instances and restarting, explicitly confirm the interrupted operation.'
            try:
                channel = await guild.fetch_channel(int(intent['destination_id']))
                settings = await apps.ensure_settings(self.db, guild.id)
                cfg = await load_config(self.db, str(guild.id))
                if not await safe_review_channel(guild, channel, cfg, settings):
                    return 'Cannot verify privacy and access to the original channel; nothing changed.'
                if confirm_missing:
                    if intent['message_id']:
                        return 'A message ID is recorded. Inspect that message instead.'
                    async for message in channel.history(limit=None):
                        if message.author.id == self.bot.user.id and any(e.footer and e.footer.text == intent['marker'] for e in message.embeds):
                            return 'A matching message exists. Inspect it and provide its ID.'
                    changed = await confirm_application_message_missing(self.db, guild.id, intent['id'], actor_id)
                    return 'After inspection, the operation was recorded missing. A new send can be requested.' if changed else 'The operation changed; inspect again.'
                if not str(message_id).isdigit():
                    return 'Provide a numeric message ID.'
                message = await channel.fetch_message(int(message_id))
                if message.author.id != self.bot.user.id or not any(e.footer and e.footer.text == intent['marker'] for e in message.embeds):
                    return 'That is not the expected bot-owned message.'
                if not await record_application_message(self.db, guild.id, intent['id'], channel.id, message.id, resolver_id=actor_id):
                    return 'Configuration or the stored application conflicts; nothing was replaced.'
                if kind == 'review':
                    app = await apps.get_application(self.db, guild.id, application_id)
                    if app and app['status'] in ('pending', 'information_requested'):
                        self.bot.add_view(ApplicationReviewView(self.bot, guild.id, application_id), message_id=message.id)
                return 'Verified message recorded without changing or deleting it.'
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError, ValueError, TypeError):
                return 'Could not verify the original channel and message history; nothing changed.'

    async def _activate_dm_session(self, guild_id: int, application_id: int, user_id: int, question_index: int):
        gid, aid, uid = str(guild_id), int(application_id), str(user_id)
        stamp = now_epoch()
        async with self.db._lock:
            c = self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                c.execute("UPDATE staff_app_dm_sessions SET state='paused',prompt_message_id=NULL,updated_at=? WHERE user_id=? AND state IN ('active','processing') AND NOT (guild_id=? AND application_id=?)", (stamp, uid, gid, aid))
                c.execute("""INSERT INTO staff_app_dm_sessions(guild_id,application_id,user_id,question_index,prompt_message_id,last_answer_message_id,state,created_at,updated_at)
                    VALUES(?,?,?, ?,NULL,NULL,'active',?,?)
                    ON CONFLICT(guild_id,application_id) DO UPDATE SET user_id=excluded.user_id,question_index=excluded.question_index,
                    prompt_message_id=NULL,last_answer_message_id=NULL,state='active',updated_at=excluded.updated_at""", (gid, aid, uid, int(question_index), stamp, stamp))
                c.commit()
            except Exception:
                c.rollback()
                raise

    async def _send_dm_question(self, guild, member, app, question_index: int):
        gid, aid, uid = str(guild.id), int(app['id']), str(member.id)
        await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='active',question_index=?,prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=? AND user_id=?", (int(question_index), now_epoch(), gid, aid, uid))
        embed = application_question_embed(app, guild.id, member.id, question_index)
        try:
            prompt = await member.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='paused',prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=? AND user_id=? AND question_index=?", (now_epoch(), gid, aid, uid, int(question_index)))
            return False
        except Exception:
            # Keep this question active with no recorded message ID. The applicant
            # can still answer with a normal DM if Discord accepted the send but
            # its response was lost; otherwise Apply can safely resume the draft.
            log.exception('Application question DM delivery unconfirmed for guild %s application %s', gid, aid)
            return False
        await self.db.execute_changed("UPDATE staff_app_dm_sessions SET prompt_message_id=?,state='active',updated_at=? WHERE guild_id=? AND application_id=? AND user_id=? AND question_index=? AND state='active'", (str(prompt.id), now_epoch(), gid, aid, uid, int(question_index)))
        return True

    async def _send_draft_intro_dm(self, guild, member, app, *, resumed=False):
        settings = await apps.get_settings(self.db, guild.id)
        if not settings or not settings.get('enabled'):
            return False, 'Applications are currently closed. Your saved draft has been kept.'
        app = await apps.get_draft(self.db, guild.id, app['id'], member.id)
        if not app:
            return False, 'This application draft is no longer available.'
        aid=int(app['id']);gid=str(guild.id);uid=str(member.id)
        question_index=_next_question_index(app)
        total=len(app.get('questions') or [])
        lock=self._dm_locks.setdefault((gid,aid),asyncio.Lock())
        async with lock:
            session=await self.db.fetchone('SELECT * FROM staff_app_dm_sessions WHERE guild_id=? AND application_id=? AND user_id=?',(gid,aid,uid))
            if session and session['state']=='active' and session['prompt_message_id'] and int(session['question_index'])==question_index:
                return True,f"Your current question ({question_index+1}/{total}) is already in your DMs. Send your answer as a normal DM message."
            stamp=now_epoch()
            await self.db.execute("""INSERT INTO staff_app_dm_sessions(guild_id,application_id,user_id,question_index,prompt_message_id,last_answer_message_id,state,created_at,updated_at)
                VALUES(?,?,?, ?,NULL,NULL,'paused',?,?) ON CONFLICT(guild_id,application_id) DO UPDATE SET
                user_id=excluded.user_id,question_index=excluded.question_index,prompt_message_id=NULL,
                state=CASE WHEN staff_app_dm_sessions.state IN ('active','processing') THEN staff_app_dm_sessions.state ELSE 'paused' END,
                updated_at=excluded.updated_at""",(gid,aid,uid,question_index,stamp,stamp))
            title=f"Application #{aid} ready" if not resumed else f"Resume application #{aid}"
            description=("Press **Continue to questions** to begin. I will ask one question at a time. "
                         "When a question appears, send your answer as a normal DM message; you do not need to reply to the embed.")
            if question_index>=total:
                description=("Your saved answers are ready to submit. Press **Continue to questions** to finish your application.")
            embed=discord.Embed(title=title,description=description,color=0x5865f2)
            embed.set_footer(text=f'staff-app-intro:{gid}:{aid}:{uid}')
            try:
                await member.send(embed=embed,view=ApplicationDMContinueView(self.bot,guild.id,aid,member.id),allowed_mentions=discord.AllowedMentions.none())
            except discord.Forbidden:
                return False,'I could not DM you. Enable server DMs and click Apply again; your saved draft is retained.'
            except Exception:
                log.exception('Could not send application start DM for guild %s application %s',gid,aid)
                return False,'I could not confirm the DM. Your draft is saved; click Apply again to retry.'
            return True,(f"I sent the **Continue to questions** button to your DMs. The first question will appear only after you press it." if not resumed else "I sent a resume button to your DMs; press it when you are ready to continue.")

    async def start_dm_conversation(self, guild, member, app):
        key=(str(guild.id),int(app['id']))
        async with self._dm_locks.setdefault(key,asyncio.Lock()):
            return await self._start_dm_conversation_locked(guild,member,app)

    async def _start_dm_conversation_locked(self, guild, member, app):
        settings = await apps.get_settings(self.db, guild.id)
        if not settings or not settings.get('enabled'):
            return False, 'Staff applications are currently closed. Your saved draft has been kept.'
        app = await apps.get_draft(self.db, guild.id, app['id'], member.id)
        if not app:
            return False, 'This application draft is no longer available.'
        question_index = _next_question_index(app)
        total = len(app.get('questions') or [])
        if question_index >= total:
            result = await self.submit_draft_for_member(guild.id, member.id, app)
            latest = await apps.get_application(self.db, guild.id, app['id'])
            complete = bool(latest and latest['status'] != 'draft')
            await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state=?,prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=?", ('complete' if complete else 'paused', now_epoch(), str(guild.id), int(app['id'])))
            return complete, result
        old = await self.db.fetchone('SELECT * FROM staff_app_dm_sessions WHERE guild_id=? AND application_id=?',(str(guild.id),int(app['id'])))
        if old and old['state']=='active' and int(old['question_index'])==question_index and old['prompt_message_id']:
            return True, f"Your current question ({question_index + 1}/{total}) is already in your DMs. Send your answer as a normal DM message."
        await self._activate_dm_session(guild.id, app['id'], member.id, question_index)
        sent = await self._send_dm_question(guild, member, app, question_index)
        if not sent:
            return False, 'I could not confirm the DM question. Enable server DMs and click Apply again; your saved answers are retained.'
        return True, f"Question {question_index + 1}/{total} is in your DMs. Send your answer as a normal DM message; I will send the next question after saving it."

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if (message.guild is not None or isinstance(getattr(message,'channel',None),discord.GroupChannel)
                or getattr(getattr(message,'author',None),'bot',False)):
            return
        if not isinstance(getattr(message,'channel',None),discord.DMChannel):
            return
        session = await self.db.fetchone("SELECT * FROM staff_app_dm_sessions WHERE user_id=? AND state='active'", (str(message.author.id),))
        if not session:
            return
        lock = self._dm_locks.setdefault((session['guild_id'],int(session['application_id'])),asyncio.Lock())
        async with lock:
            session = await self.db.fetchone("SELECT * FROM staff_app_dm_sessions WHERE guild_id=? AND application_id=? AND user_id=? AND state='active'", (session['guild_id'],session['application_id'],str(message.author.id)))
            if not session or str(message.id)==str(session['last_answer_message_id'] or ''):
                return
            guild = self.bot.get_guild(int(session['guild_id']))
            if guild is None:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='paused',updated_at=? WHERE guild_id=? AND application_id=?", (now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send('The application server is unavailable. Your saved answers are safe; click Apply again when it is available.')
            settings = await apps.get_settings(self.db,guild.id)
            if not settings or not settings.get('enabled'):
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='paused',updated_at=? WHERE guild_id=? AND application_id=?", (now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send('Applications are currently closed. Your draft is saved; click Apply again after they reopen.')
            app = await apps.get_draft(self.db,guild.id,session['application_id'],message.author.id)
            if not app:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='complete',updated_at=? WHERE guild_id=? AND application_id=?", (now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send('This application is no longer an active draft.')
            index = _next_question_index(app)
            questions = app.get('questions') or []
            if index >= len(questions):
                result = await self.submit_draft_for_member(guild.id,message.author.id,app)
                latest = await apps.get_application(self.db,guild.id,app['id'])
                complete = bool(latest and latest['status']!='draft')
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state=?,updated_at=? WHERE guild_id=? AND application_id=?", ('complete' if complete else 'paused',now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send(result)
            if int(session['question_index']) != index:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET question_index=?,prompt_message_id=NULL,state='paused',updated_at=? WHERE guild_id=? AND application_id=?", (index,now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send('I saved your last answer. Click Apply in the server to resume with the next question.')
            question = questions[index]
            answer = str(getattr(message,'content','') or '').strip()
            skipped = answer.casefold()=='skip'
            required = bool(question.get('required',True))
            if skipped and required:
                return await message.channel.send('This question is required. Send a non-empty DM message as your answer.')
            if skipped:
                answer=''
            if not answer and required:
                return await message.channel.send('This question is required. Please send a non-empty answer.')
            limit=min(int(question.get('max_length',1000) or 1000),MAX_DM_ANSWER)
            units=len(answer.encode('utf-16-le'))//2
            if units>limit:
                return await message.channel.send(f'That answer is too long ({units}/{limit} characters). Send a shorter DM message to answer this question.')
            await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='processing',last_answer_message_id=?,updated_at=? WHERE guild_id=? AND application_id=? AND state='active'", (str(message.id),now_epoch(),session['guild_id'],session['application_id']))
            try:
                saved=await apps.save_answers(self.db,guild.id,app['id'],message.author.id,{str(question['id']):answer})
            except ValueError as exc:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='active',updated_at=? WHERE guild_id=? AND application_id=?", (now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send(str(exc))
            if not saved:
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='paused',updated_at=? WHERE guild_id=? AND application_id=?", (now_epoch(),session['guild_id'],session['application_id']))
                return await message.channel.send('I could not save that answer. Click Apply in the server to resume your draft.')
            app=await apps.get_draft(self.db,guild.id,session['application_id'],message.author.id)
            next_index=_next_question_index(app)
            if next_index<len(app.get('questions') or []):
                await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state='active',question_index=?,prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=?", (next_index,now_epoch(),session['guild_id'],session['application_id']))
                await self._send_dm_question(guild,message.author,app,next_index)
                return
            result=await self.submit_draft_for_member(guild.id,message.author.id,app)
            latest=await apps.get_application(self.db,guild.id,app['id'])
            complete=bool(latest and latest['status']!='draft')
            await self.db.execute_changed("UPDATE staff_app_dm_sessions SET state=?,question_index=?,prompt_message_id=NULL,updated_at=? WHERE guild_id=? AND application_id=?", ('complete' if complete else 'paused',len(questions),now_epoch(),session['guild_id'],session['application_id']))
            if not complete or not latest or latest.get('applicant_dm_state')!='sent':
                await message.channel.send(result)

    async def start_or_resume(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        assert guild and isinstance(member, discord.Member)
        settings = await apps.ensure_settings(self.db, guild.id)
        if not settings.get('enabled'):
            return await interaction.response.send_message('Staff applications are currently closed.', ephemeral=True)
        questions = await apps.list_questions(self.db, guild.id, active_only=True)
        if not questions:
            return await interaction.response.send_message('Applications are not available right now (no questions are configured). Please contact a manager.', ephemeral=True)

        existing = await apps.active_application_for_user(self.db, guild.id, member.id)
        if existing:
            status = existing.get('status')
            if status == 'pending':
                return await interaction.response.send_message(f"Your application #{existing['id']} is already pending review.", ephemeral=True)
            if status == 'information_requested':
                view = ApplicationDMInfoView(self.bot, guild.id, int(existing['id']), member.id)
                req = _trim(existing.get('information_request') or 'A reviewer requested more information.', 1500)
                await interaction.response.defer(ephemeral=True,thinking=True)
                try:
                    await member.send(
                        embed=discord.Embed(title=f"Application #{existing['id']} — response needed", description=req, color=0x3498db),
                        view=view, allowed_mentions=discord.AllowedMentions.none(),
                    )
                except Exception:
                    return await interaction.followup.send('I could not DM you. Enable server DMs, then click Apply again to respond to the request.', ephemeral=True)
                return await interaction.followup.send(f"I sent the information request for application #{existing['id']} to your DMs.", ephemeral=True)
            if status == 'draft':
                await interaction.response.defer(ephemeral=True,thinking=True)
                sent, result = await self._send_draft_intro_dm(guild, member, existing, resumed=True)
                return await interaction.followup.send(result, ephemeral=True)

        await interaction.response.defer(ephemeral=True,thinking=True)
        aid, reason = await apps.create_draft(self.db, guild.id, member.id)
        if not aid:
            return await interaction.followup.send(reason, ephemeral=True)
        app = await apps.get_draft(self.db, guild.id, aid, member.id)
        if not app:
            return await interaction.followup.send('Could not start an application draft. Please try again.', ephemeral=True)
        sent, result = await self._send_draft_intro_dm(guild, member, app)
        return await interaction.followup.send(result, ephemeral=True)

    async def submit_draft(self, interaction: discord.Interaction, draft: dict):
        guild = interaction.guild
        member = interaction.user
        if not guild or not isinstance(member, discord.Member):
            return 'Applications can only be submitted in a server.'
        return await self._submit_draft_for_guild_member(guild, member.id, draft)

    async def submit_draft_for_member(self, guild_id: int, user_id: int, draft: dict):
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            return 'The application server is unavailable. Your saved answers are retained; try again later.'
        member = guild.get_member(int(user_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(user_id))
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                member = None
        if member is None:
            return 'You must still be a member of the server to submit. Your saved answers are retained.'
        return await self._submit_draft_for_guild_member(guild, member.id, draft)

    async def _submit_draft_for_guild_member(self, guild, user_id: int, draft: dict):
        settings = await apps.ensure_settings(self.db, guild.id)
        if not settings.get('enabled'):
            return 'Applications are currently closed. Your saved answers are retained.'
        ok, reason = await apps.submit(self.db, guild.id, draft['id'], user_id)
        if not ok:
            return reason
        app = await apps.get_application(self.db, guild.id, draft['id'])
        if not app:
            return 'Application was submitted but could not be loaded.'
        # The application is already durable. Message creation is separately
        # reserved so an ambiguous Discord response cannot lead to duplicates.
        posted, review_err = await self._post_application_message(guild, app, settings, 'review', user_id)
        await self._deliver_application_dms(guild, app['id'])
        if not posted:
            log.warning('Application %s submitted in guild %s but review message was not posted: %s', app['id'], guild.id, review_err)
            return f"Application #{app['id']} submitted. Managers have not been notified automatically because the review channel is not available ({review_err})."
        return f"Application #{app['id']} submitted. It is now pending private review."

    async def _can_review_interaction(self, interaction: discord.Interaction, application_id: int, *, allow_ephemeral_response: bool = False) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        settings = await apps.ensure_settings(self.db, interaction.guild.id)
        if not (is_reviewer_member(interaction.user, settings) or sensitive_manager(interaction.user, await load_config(self.db, str(interaction.guild.id)))):
            return False
        app = await apps.get_application(self.db, interaction.guild.id, application_id)
        if not app:
            return False
        # A copied or stale component must never authorize a decision. Modal
        # submissions can carry the originating message, while slash commands
        # have no message and are still restricted to the configured channel.
        if interaction.message:
            is_ephemeral_response = bool(getattr(getattr(interaction.message, 'flags', None), 'ephemeral', False))
            if not (allow_ephemeral_response and is_ephemeral_response):
                if not app.get('review_message_id') or str(interaction.message.id) != str(app['review_message_id']):
                    return False
        channel = interaction.channel
        if not channel or str(channel.id) != str(settings.get('review_channel_id')):
            return False
        # Recheck effective privacy on every interaction, not just at setup.
        cfg = await load_config(self.db, str(interaction.guild.id))
        if isinstance(channel, discord.TextChannel):
            if not await safe_review_channel(interaction.guild, channel, cfg, settings):
                return False
        else:
            return False
        return True

    async def _refresh_review_message(self, guild: discord.Guild, app: dict, *, view: discord.ui.View | None = None):
        msg_id = app.get('review_message_id')
        ch_id = app.get('review_channel_id')
        if not msg_id or not ch_id:
            return False
        channel = guild.get_channel(int(ch_id))
        if channel is None:
            try:
                channel = await guild.fetch_channel(int(ch_id))
            except Exception:
                return False
        settings = await apps.ensure_settings(self.db, guild.id)
        cfg = await load_config(self.db, str(guild.id))
        if not await safe_review_channel(guild, channel, cfg, settings):
            return False
        try:
            msg = await channel.fetch_message(int(msg_id))
            embed = application_embed(app, guild=guild)
            await msg.edit(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
            return True
        except Exception:
            return False

    async def _archive_application(self, guild: discord.Guild, app: dict, settings: dict):
        return await self._post_application_message(guild, app, settings, 'archive', app.get('reviewer_id') or app['user_id'])

    async def handle_request_info(self, interaction: discord.Interaction, application_id: int, note: str):
        if not await self._can_review_interaction(interaction, application_id):
            return await self._respond(interaction, 'Only authorised reviewers can use this control in the verified review channel.')
        note = (note or '').strip()
        if not note:
            return await self._respond(interaction, 'An information request note is required.')
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            changed = await apps.request_information(self.db, interaction.guild.id, application_id, interaction.user.id, note)
        except ValueError as e:
            return await self._respond(interaction, str(e))
        if not changed:
            return await self._respond(interaction, 'This application is no longer pending.')
        app = await apps.get_application(self.db, interaction.guild.id, application_id)
        # update review message
        await self._refresh_review_message(interaction.guild, app, view=ApplicationReviewView(self.bot, interaction.guild.id, application_id))
        await self._deliver_application_dms(interaction.guild, application_id)
        current = await apps.get_application(self.db, interaction.guild.id, application_id)
        dm_state = current['applicant_dm_state']
        await self._respond(interaction, f'Information requested from the applicant. DM status: {dm_state}.')

    async def handle_info_response_for_member(self, guild_id: int, application_id: int, user_id: int, response: str):
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            return 'The application server is unavailable. Try again later.'
        try:
            member = guild.get_member(int(user_id)) or await guild.fetch_member(int(user_id))
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            member = None
        if member is None:
            return 'You must still be a member of the server to respond to this request.'
        app = await apps.get_application(self.db, guild.id, application_id)
        if not app or str(app.get('user_id')) != str(user_id):
            return 'Application not found.'
        if app.get('status') != 'information_requested':
            return 'This application is not waiting for your response.'
        try:
            ok = await apps.answer_information(self.db, guild.id, application_id, user_id, response)
        except ValueError as exc:
            return str(exc)
        if not ok:
            return 'Could not save your response.'
        app = await apps.get_application(self.db, guild.id, application_id)
        await self._refresh_review_message(guild, app, view=ApplicationReviewView(self.bot, guild.id, application_id))
        return f'Your response for application #{application_id} was submitted. It is pending review again.'

    async def handle_info_response(self, interaction: discord.Interaction, application_id: int, response: str):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return await self._respond(interaction, 'Server only.')
        app = await apps.get_application(self.db, guild.id, application_id)
        if not app or str(app.get('user_id')) != str(interaction.user.id):
            return await self._respond(interaction, 'Application not found.')
        if app.get('status') != 'information_requested':
            return await self._respond(interaction, 'This application is not waiting for your response.')
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            ok = await apps.answer_information(self.db, guild.id, application_id, interaction.user.id, response)
        except ValueError as e:
            return await self._respond(interaction, str(e))
        if not ok:
            return await self._respond(interaction, 'Could not save your response.')
        app = await apps.get_application(self.db, guild.id, application_id)
        # update review message (still pending) - keep controls
        await self._refresh_review_message(guild, app, view=ApplicationReviewView(self.bot, guild.id, application_id))
        # The existing private review message is refreshed above. Do not create
        # an untracked second Discord message; reviewers can also use /applications view.
        await self._respond(interaction, f'Your response for application #{application_id} was submitted. It is pending review again.')

    async def handle_decision(self, interaction: discord.Interaction, application_id: int, decision: str, reason: str, *, allow_ephemeral_response: bool = False):
        if not await self._can_review_interaction(interaction, application_id, allow_ephemeral_response=allow_ephemeral_response):
            return await self._respond(interaction, 'Only authorised reviewers can use this control in the verified review channel.')
        reason = (reason or '').strip()
        if not reason:
            return await self._respond(interaction, 'A decision reason is required.')
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        # atomic DB decision
        try:
            changed = await apps.decide(self.db, interaction.guild.id, application_id, interaction.user.id, decision, reason)
        except ValueError as e:
            return await self._respond(interaction, str(e))
        if not changed:
            return await self._respond(interaction, 'This application is no longer pending (another reviewer may have decided it).')

        app = await apps.get_application(self.db, interaction.guild.id, application_id)
        settings = await apps.ensure_settings(self.db, interaction.guild.id)

        # update review message (remove controls)
        await self._refresh_review_message(interaction.guild, app, view=None)

        # archive
        archived, archive_err = await self._archive_application(interaction.guild, app, settings)

        await self._deliver_application_dms(interaction.guild, application_id)
        current = await apps.get_application(self.db, interaction.guild.id, application_id)
        dm_state = current['decision_dm_state']

        role_result = 'no roles configured'
        if decision == 'accepted':
            role_result = await self.apply_role_intents_for_application(interaction.guild, int(app['id']))
            # Optional onboarding is dispatched by the durable intent worker;
            # the acceptance transaction created the intent before this response.

        msg = f"Application #{app['id']} {decision}. DM: {dm_state}. Archive: {'posted' if archived else (archive_err or 'not posted')}."
        if decision == 'accepted':
            msg += f' Roles: {role_result}.'
        await self._respond(interaction, msg)

    async def _maybe_trigger_onboarding(self, guild: discord.Guild, user_id: int, application_id: int):
        """Idempotently feed an accepted member to the existing onboarding service."""
        async def audit(kind):
            await self.db.execute('INSERT INTO staff_app_events(guild_id,application_id,actor_id,kind,created_at) VALUES(?,?,?,?,?)',
                                  (str(guild.id), int(application_id), str(user_id), kind, now_epoch()))
        service=self.bot.get_cog('StaffOnboarding')
        if service is None:
            return 'retry'
        settings=await self.db.fetchone('SELECT enabled,baseline_ready FROM staff_onboarding_settings WHERE guild_id=?',(str(guild.id),))
        if not settings or not settings['enabled'] or not settings['baseline_ready']:
            await audit('onboarding_trigger_not_ready')
            return 'skipped'
        try:
            member=await guild.fetch_member(int(user_id))
        except discord.NotFound:
            await audit('onboarding_trigger_member_unavailable')
            return 'skipped'
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
            return 'retry'
        from core.staff_onboarding import choose_staff_role
        roles=await self.db.fetchall('SELECT role_id FROM staff_onboarding_roles WHERE guild_id=?',(str(guild.id),))
        chosen=choose_staff_role(member,roles)
        if not chosen:
            await audit('onboarding_trigger_no_matching_role')
            return 'skipped'
        try:
            await service.observe(guild,member)
        except Exception:
            log.exception('Application onboarding trigger failed for guild %s application %s',guild.id,application_id)
            await audit('onboarding_trigger_failed')
            return 'retry'
        await self.db.execute('INSERT INTO staff_app_events(guild_id,application_id,actor_id,kind,created_at) VALUES(?,?,?,?,?)',
                              (str(guild.id),int(application_id),str(user_id),'onboarding_trigger_processed',now_epoch()))
        return 'done'

    async def _process_onboarding_intents(self):
        rows=await self.db.fetchall("SELECT * FROM staff_app_onboarding_intents WHERE state='pending' ORDER BY created_at,guild_id,application_id LIMIT 25")
        for row in rows:
            application=await self.db.fetchone('SELECT status FROM staff_applications WHERE guild_id=? AND id=?',(row['guild_id'],row['application_id']))
            if not application or application['status']!='accepted':
                await self.db.execute("UPDATE staff_app_onboarding_intents SET state='skipped',updated_at=?,last_error='Application is no longer accepted' WHERE guild_id=? AND application_id=? AND state='pending'",(now_epoch(),row['guild_id'],row['application_id']))
                continue
            role_states=await self.db.fetchall('SELECT state FROM staff_app_role_intents WHERE guild_id=? AND application_id=?',(row['guild_id'],row['application_id']))
            if any(item['state']!='applied' for item in role_states):
                continue
            claimed=await self.db.execute_changed("UPDATE staff_app_onboarding_intents SET state='processing',updated_at=?,last_error=NULL WHERE guild_id=? AND application_id=? AND state='pending'",(now_epoch(),row['guild_id'],row['application_id']))
            if not claimed:continue
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None:
                await self.db.execute("UPDATE staff_app_onboarding_intents SET state='pending',updated_at=?,last_error='Guild is not currently available' WHERE guild_id=? AND application_id=? AND state='processing'",(now_epoch(),row['guild_id'],row['application_id']))
                continue
            try:
                result=await self._maybe_trigger_onboarding(guild,int(row['user_id']),int(row['application_id']))
            except Exception as exc:
                log.exception('Application onboarding intent failed for guild %s application %s',row['guild_id'],row['application_id'])
                result='retry';error=str(exc)[:500]
            else:error='Onboarding is unavailable or the accepted member could not be verified.' if result=='retry' else None
            state={'done':'done','skipped':'skipped','retry':'pending'}.get(result,'pending')
            await self.db.execute('UPDATE staff_app_onboarding_intents SET state=?,updated_at=?,last_error=? WHERE guild_id=? AND application_id=? AND state=\'processing\'',(state,now_epoch(),error,row['guild_id'],row['application_id']))

    async def apply_role_intents_for_application(self, guild: discord.Guild, application_id: int, *, retry_failed=False) -> str:
        lock = self._role_locks.setdefault((str(guild.id), int(application_id)), asyncio.Lock())
        async with lock:
            return await self._apply_role_intents(guild, application_id, retry_failed=retry_failed)

    async def _apply_role_intents(self, guild, application_id, *, retry_failed=False):
        app = await apps.get_application(self.db, guild.id, application_id)
        if not app or app.get('status') != 'accepted':
            return 'not accepted'
        intents = await self.db.fetchall('SELECT * FROM staff_app_role_intents WHERE guild_id=? AND application_id=? ORDER BY role_id',
                                         (str(guild.id), int(application_id)))
        if not intents:
            await apps.set_role_apply_state(self.db, guild.id, application_id, 'no_roles', None)
            return 'no roles configured'
        try:
            # Reconcile against current Discord membership, not a stale cache.
            member = await guild.fetch_member(int(app['user_id']))
        except discord.NotFound:
            await apps.set_role_apply_state(self.db, guild.id, application_id, 'member_missing', 'Member not found in server.')
            for it in intents:
                if it['state'] in ('pending', 'failed'):
                    await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'failed', 'Member not found in server.')
            return 'member not found'
        except (discord.HTTPException, discord.ClientException, aiohttp.ClientError, asyncio.TimeoutError):
            # A failed lookup does not prove the applicant left. Keep pending
            # intents queued so the durable worker can retry after the outage.
            await apps.set_role_apply_state(
                self.db, guild.id, application_id, 'pending',
                'Could not verify applicant membership; role assignments remain queued for retry.',
            )
            return 'member lookup unavailable; will retry'
        applied = 0
        failed = 0
        for it in intents:
            if it['state'] == 'applied':
                applied += 1
                continue
            if it['state'] != 'pending' and not (retry_failed and it['state'] == 'failed'):
                failed += 1
                continue
            role = guild.get_role(int(it['role_id']))
            if role is None:
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'failed', 'Role no longer exists.')
                failed += 1
                continue
            if role.managed:
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'failed', 'Role is managed.')
                failed += 1
                continue
            if guild.me is None or role >= guild.me.top_role:
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'failed', 'Bot role hierarchy too low.')
                failed += 1
                continue
            if role in member.roles:
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'applied', None)
                applied += 1
                continue
            changed = await self.db.execute_changed("UPDATE staff_app_role_intents SET state='applying',updated_at=? WHERE guild_id=? AND application_id=? AND role_id=? AND state=?", (now_epoch(), str(guild.id), int(application_id), it['role_id'], it['state']))
            if not changed:
                failed += 1
                continue
            try:
                await member.add_roles(role, reason=f"Accepted staff application #{application_id}")
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'applied', None)
                applied += 1
            except discord.Forbidden:
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'failed', 'Forbidden (check role hierarchy/permissions).')
                failed += 1
            except Exception:
                await apps.mark_role_intent(self.db, guild.id, application_id, it['role_id'], 'uncertain', 'Assignment unconfirmed; inspect member roles before resolving.')
                failed += 1
        state = 'applied' if failed == 0 else ('partial' if applied > 0 else 'failed')
        await apps.set_role_apply_state(self.db, guild.id, application_id, state, None if failed == 0 else f'{failed} role(s) need attention')
        return f'{applied} applied, {failed} failed'

    async def resolve_role_intent(self, guild, application_id, role_id, actor_id, *, retry_if_missing=False, confirm_interrupted=False):
        lock = self._role_locks.setdefault((str(guild.id), int(application_id)), asyncio.Lock())
        async with lock:
            row = await self.db.fetchone("SELECT i.*,a.status FROM staff_app_role_intents i JOIN staff_applications a ON a.guild_id=i.guild_id AND a.id=i.application_id WHERE i.guild_id=? AND i.application_id=? AND i.role_id=?", (str(guild.id), int(application_id), str(role_id)))
            if not row or row['status'] != 'accepted' or row['state'] not in ('applying', 'uncertain', 'failed'):
                return 'No failed or unconfirmed assignment for an accepted application.'
            if row['state'] == 'applying' and not confirm_interrupted:
                return 'Assignment may still be running. Stop all other bot instances and confirm it was interrupted first.'
            if row['state'] == 'failed' and not retry_if_missing:
                return 'This assignment failed definitively. Explicitly request retry after inspecting the member and bot permissions.'
            role = guild.get_role(int(role_id))
            if role is None:
                return 'Role no longer exists; nothing changed.'
            try:
                member = await guild.fetch_member(int(row['user_id']))
            except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                return 'Could not verify current member roles; nothing changed.'
            if role in member.roles:
                new_state = 'applied'
            elif retry_if_missing:
                new_state = 'pending'
            else:
                return 'Role is currently absent. After review, explicitly request retry if appropriate.'
            async with self.db._lock:
                c = self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    changed = c.execute("UPDATE staff_app_role_intents SET state=?,updated_at=?,error=NULL WHERE guild_id=? AND application_id=? AND role_id=? AND state=?", (new_state, now_epoch(), str(guild.id), int(application_id), str(role_id), row['state'])).rowcount
                    if changed:
                        c.execute('INSERT INTO staff_app_events(guild_id,application_id,actor_id,kind,created_at) VALUES(?,?,?,?,?)', (str(guild.id), int(application_id), str(actor_id), 'role_reconciled_'+new_state, now_epoch()))
                        states = [r['state'] for r in c.execute('SELECT state FROM staff_app_role_intents WHERE guild_id=? AND application_id=?', (str(guild.id), int(application_id))).fetchall()]
                        if states and all(state == 'applied' for state in states):
                            summary, error = 'applied', None
                        elif 'applied' in states:
                            summary, error = 'partial', 'One or more role assignments need attention.'
                        else:
                            summary, error = 'failed', 'One or more role assignments need attention.'
                        c.execute('UPDATE staff_applications SET role_apply_state=?,role_apply_error=?,updated_at=? WHERE guild_id=? AND id=?', (summary, error, now_epoch(), str(guild.id), int(application_id)))
                    c.commit()
                except Exception:
                    c.rollback(); raise
            if not changed:
                return 'Operation changed; inspect again.'
            return 'Verified current member role; assignment recorded.' if new_state == 'applied' else 'Role absent after inspection; a retry was explicitly queued.'

    @commands.Cog.listener()
    async def on_member_remove(self,member:discord.Member):
        try:
            count=await apps.close_open_applications_for_departed_member(self.db,member.guild.id,member.id)
            if count:log.info('Closed %s open application(s) after member departure in guild %s',count,member.guild.id)
        except Exception:
            log.exception('Could not apply configured application departure policy for guild %s',member.guild.id)

    async def _role_worker(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                if getattr(getattr(self.bot, 'runtime', None), 'emergency', False):
                    await asyncio.sleep(60)
                    continue
                dm_guilds = await self.db.fetchall("SELECT DISTINCT guild_id FROM staff_app_dm_outbox WHERE state='pending' ORDER BY guild_id LIMIT 25")
                for row in dm_guilds:
                    guild = self.bot.get_guild(int(row['guild_id']))
                    if guild:
                        await self._deliver_application_dms(guild)
                rows = await self.db.fetchall("SELECT DISTINCT guild_id, application_id FROM staff_app_role_intents WHERE state='pending' ORDER BY updated_at IS NULL DESC, updated_at ASC LIMIT 25")
                for row in rows:
                    # only process accepted applications
                    app = await self.db.fetchone('SELECT status FROM staff_applications WHERE guild_id=? AND id=?', (row['guild_id'], row['application_id']))
                    if not app or app['status'] != 'accepted':
                        continue
                    guild = self.bot.get_guild(int(row['guild_id']))
                    if guild is None:
                        continue
                    await self.apply_role_intents_for_application(guild, int(row['application_id']))
                await self._process_onboarding_intents()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Application role reconciliation worker failed')
            await asyncio.sleep(60)


class ApplicationsQuestionsGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='questions', description='Configure application questions')
        self.bot = bot

    async def _manager_only(self, interaction: discord.Interaction) -> bool:
        if not await is_manager(interaction, self.bot.db):
            await interaction.response.send_message('Only Manager+ and administrators can manage application questions.', ephemeral=True)
            return False
        return True

    @app_commands.command(name='list', description='List configured application questions')
    async def list_cmd(self, interaction: discord.Interaction):
        if not await self._manager_only(interaction):
            return
        rows = await apps.list_questions(self.bot.db, interaction.guild.id, active_only=True)
        if not rows:
            return await interaction.response.send_message('No active application questions are configured.', ephemeral=True)
        embed = discord.Embed(title='Application questions', color=0x5865f2)
        for q in rows:
            embed.add_field(
                name=f"#{q['position']} · ID {q['id']} · {'required' if q['required'] else 'optional'} · {q['style']}",
                value=_trim(q['label'], 1024),
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name='add', description='Add an application question')
    @app_commands.choices(style=[app_commands.Choice(name='Short answer', value='short'), app_commands.Choice(name='Paragraph', value='paragraph')])
    async def add(self, interaction: discord.Interaction, label: str, required: bool = True, max_length: app_commands.Range[int, 1, 4000] = 1000, style: app_commands.Choice[str] = None):
        if not await self._manager_only(interaction):
            return
        try:
            qid, msg = await apps.add_question(self.bot.db, interaction.guild.id, label, required=required, max_length=int(max_length), style=(style.value if style else 'paragraph'), actor_id=interaction.user.id)
        except ValueError as e:
            return await interaction.response.send_message(str(e), ephemeral=True)
        await interaction.response.send_message(f'{msg}' + (f' (ID {qid})' if qid else ''), ephemeral=True)

    @app_commands.command(name='edit', description='Edit an application question')
    @app_commands.choices(style=[app_commands.Choice(name='Short answer', value='short'), app_commands.Choice(name='Paragraph', value='paragraph')])
    async def edit(self, interaction: discord.Interaction, question_id: int, label: str = None, required: bool = None, max_length: app_commands.Range[int, 1, 4000] = None, style: app_commands.Choice[str] = None):
        if not await self._manager_only(interaction):
            return
        try:
            ok, msg = await apps.edit_question(self.bot.db, interaction.guild.id, question_id, label=label, required=required, max_length=(int(max_length) if max_length is not None else None), style=(style.value if style else None), actor_id=interaction.user.id)
        except ValueError as e:
            return await interaction.response.send_message(str(e), ephemeral=True)
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name='remove', description='Remove an application question')
    async def remove(self, interaction: discord.Interaction, question_id: int):
        if not await self._manager_only(interaction):
            return
        ok, msg = await apps.remove_question(self.bot.db, interaction.guild.id, question_id, actor_id=interaction.user.id)
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name='reorder', description='Move a question to a new position')
    async def reorder(self, interaction: discord.Interaction, question_id: int, new_position: app_commands.Range[int, 1, 25]):
        if not await self._manager_only(interaction):
            return
        ok, msg = await apps.reorder_question(self.bot.db, interaction.guild.id, question_id, int(new_position), actor_id=interaction.user.id)
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name='preview', description='Preview the application questions as applicants will see them')
    async def preview(self, interaction: discord.Interaction):
        if not await self._manager_only(interaction):
            return
        rows = await apps.list_questions(self.bot.db, interaction.guild.id, active_only=True)
        if not rows:
            return await interaction.response.send_message('No active application questions are configured.', ephemeral=True)
        embed = discord.Embed(title='Application question preview', description=f'{len(rows)} question(s), asked one at a time after applicants press Continue to questions in DMs. They send normal DM messages as answers.', color=0x5865f2)
        for q in rows:
            req = 'required' if q['required'] else 'optional'
            embed.add_field(name=f"#{q['position']} · {req} · max {q['max_length']}", value=_trim(q['label'], 1024), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class ApplicationConfigChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, bot, field, label):
        self.bot, self.field = bot, field
        super().__init__(placeholder=label, channel_types=[discord.ChannelType.text], min_values=0, max_values=1)

    async def callback(self, interaction):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        if not interaction.guild:
            return await interaction.response.send_message('Server only.', ephemeral=True)
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        selected = self.values[0] if self.values else None
        channel = None
        if selected is not None:
            # Resolve the component value through this guild's cache/API. ChannelSelect
            # values can be partial channel objects on some discord.py/API paths, so
            # validating the raw value with isinstance(TextChannel) is too brittle.
            selected_id = getattr(selected, 'id', None)
            if selected_id is None:
                return await interaction.response.send_message('I could not resolve that channel. Please select a text channel from this server again.', ephemeral=True)
            channel = interaction.guild.get_channel(int(selected_id))
            if channel is None:
                try:
                    channel = await interaction.guild.fetch_channel(int(selected_id))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    channel = None
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != interaction.guild.id:
                return await interaction.response.send_message('Choose a text channel in this server.', ephemeral=True)
        if channel:
            if self.field == 'panel_channel_id':
                p = channel.permissions_for(interaction.guild.me) if interaction.guild.me else None
                if not p or not all(getattr(p, x, False) for x in ('view_channel', 'send_messages', 'embed_links')):
                    return await interaction.response.send_message('The bot needs View Channel, Send Messages, and Embed Links in the panel channel.', ephemeral=True)
            else:
                cfg = await load_config(self.bot.db, str(interaction.guild.id))
                if not await safe_review_channel(interaction.guild, channel, cfg, settings):
                    return await interaction.response.send_message('This destination must be verifiably private to configured reviewers/managers, with bot access. Nothing changed.', ephemeral=True)
        target_id = str(channel.id) if channel else None
        if settings.get('enabled') and str(settings.get(self.field) or '') != str(target_id or ''):
            return await interaction.response.send_message('Close applications with `/applications close` before changing live channel destinations.', ephemeral=True)
        changes = {self.field: target_id}
        if self.field == 'panel_channel_id':
            changes['panel_message_id'] = None
        await apps.set_settings(self.bot.db, interaction.guild.id, **changes)
        await interaction.response.send_message(('Saved ' + (channel.mention if channel else 'no channel') + '. Existing messages were not changed.') if channel else 'Channel cleared. Existing messages were not changed.', ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class ApplicationConfigRoleSelect(discord.ui.RoleSelect):
    def __init__(self, bot, field, label):
        self.bot, self.field = bot, field
        super().__init__(placeholder=label, min_values=0, max_values=25)

    async def callback(self, interaction):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        guild = interaction.guild
        roles = list(self.values)
        current = await apps.ensure_settings(self.bot.db, guild.id)
        selected_ids = [str(r.id) for r in roles]
        if current.get('enabled') and sorted(map(str, current.get(self.field) or [])) != sorted(selected_ids):
            return await interaction.response.send_message('Close applications with `/applications close` before changing live role access.', ephemeral=True)
        for role in roles:
            if role.guild.id != guild.id or role.is_default() or role.managed:
                return await interaction.response.send_message('Choose assignable server roles other than @everyone and managed roles.', ephemeral=True)
            if self.field == 'accepted_role_ids' and (not guild.me or not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role):
                return await interaction.response.send_message('The bot needs Manage Roles, and its highest role must be above every acceptance role.', ephemeral=True)
        await apps.set_settings(self.bot.db, guild.id, **{self.field: [str(r.id) for r in roles]})
        await interaction.response.send_message('Application roles saved.', ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class ApplicationConfigDetailsModal(SafeModal):
    def __init__(self, bot, guild_id, settings):
        super().__init__(title='Application settings')
        self.bot, self.guild_id = bot, int(guild_id)
        self.cooldown = discord.ui.TextInput(label='Reapplication cooldown (seconds)', required=True, max_length=10, default=str(int(settings.get('cooldown_seconds') or 0)))
        self.instructions = discord.ui.TextInput(label='Applicant panel instructions', style=discord.TextStyle.paragraph, required=False, max_length=1000, default=str(settings.get('instructions') or ''))
        self.add_item(self.cooldown); self.add_item(self.instructions)

    async def on_submit(self, interaction):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        try:
            cooldown = int(str(self.cooldown.value).strip())
            if not 0 <= cooldown <= 31536000:
                raise ValueError
        except (TypeError, ValueError):
            return await interaction.response.send_message('Cooldown must be a whole number from 0 to 31536000 seconds.', ephemeral=True)
        await apps.set_settings(self.bot.db, self.guild_id, cooldown_seconds=cooldown, instructions=str(self.instructions.value or '').strip())
        await interaction.response.send_message('Cooldown and panel instructions saved. Repost the panel for instruction changes to appear.', ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class ApplicationRolePickerView(SafeView):
    def __init__(self, bot, field, label):
        super().__init__(timeout=300)
        self.add_item(ApplicationConfigRoleSelect(bot, field, label))


class ApplicationDepartureSelect(discord.ui.Select):
    def __init__(self, bot):
        self.bot = bot
        super().__init__(placeholder='When an applicant leaves the server', min_values=1, max_values=1,
                         options=[discord.SelectOption(label='Retain open applications', value='retain'),
                                  discord.SelectOption(label='Close open applications; retain content', value='close_open')])

    async def callback(self, interaction):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        await apps.set_settings(self.bot.db, interaction.guild.id, departure_policy=self.values[0])
        await interaction.response.send_message('Applicant departure policy saved.', ephemeral=True)


class ApplicationAdvancedView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=300)
        self.bot = bot
        self.add_item(ApplicationDepartureSelect(bot))

    @discord.ui.button(label='Toggle onboarding handoff', style=discord.ButtonStyle.secondary)
    async def onboarding(self, interaction, button):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        enabled = not bool(settings.get('trigger_onboarding'))
        await apps.set_settings(self.bot.db, interaction.guild.id, trigger_onboarding=enabled)
        await interaction.response.send_message('Application acceptance handoff to onboarding is now ' + ('enabled.' if enabled else 'disabled.') + ' Verify onboarding is configured before accepting applications.', ephemeral=True)

    @discord.ui.button(label='Next steps', style=discord.ButtonStyle.primary)
    async def next_steps(self, interaction, button):
        await interaction.response.send_message('Add questions with `/applications questions add`, review them with `/applications questions preview`, post or repost a panel with `/applications panel`, and open or close submissions whenever you need with `/applications open` or `/applications close`.', ephemeral=True)


class ApplicationConfigView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=900)
        self.bot = bot
        for field, label in (('panel_channel_id', 'Panel channel (public)'), ('review_channel_id', 'Private review channel'), ('accepted_channel_id', 'Private accepted archive'), ('denied_channel_id', 'Private denied archive')):
            self.add_item(ApplicationConfigChannelSelect(bot, field, label))

    @discord.ui.button(label='Reviewer roles', style=discord.ButtonStyle.secondary, row=4)
    async def reviewer_roles(self, interaction, button):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        await interaction.response.send_message('Choose all authorised reviewer roles. Clear the selection to remove them.', view=ApplicationRolePickerView(self.bot, 'reviewer_role_ids', 'Reviewer roles'), ephemeral=True)

    @discord.ui.button(label='Acceptance roles', style=discord.ButtonStyle.secondary, row=4)
    async def accepted_roles(self, interaction, button):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        await interaction.response.send_message('Choose roles the bot may assign. Its role must be above every selected role.', view=ApplicationRolePickerView(self.bot, 'accepted_role_ids', 'Roles granted on acceptance'), ephemeral=True)

    @discord.ui.button(label='Cooldown and instructions', style=discord.ButtonStyle.secondary, row=4)
    async def details(self, interaction, button):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        await interaction.response.send_modal(ApplicationConfigDetailsModal(self.bot, interaction.guild.id, settings))

    @discord.ui.button(label='More settings and next steps', style=discord.ButtonStyle.primary, row=4)
    async def actions(self, interaction, button):
        if not await is_manager(interaction, self.bot.db):
            return await interaction.response.send_message('Only Manager+ can configure applications.', ephemeral=True)
        await interaction.response.send_message('Configure handoff and applicant-departure behavior here.', view=ApplicationAdvancedView(self.bot), ephemeral=True)


class ApplicationsGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='applications', description='Staff application system')
        self.bot = bot
        self.add_command(ApplicationsQuestionsGroup(bot))

    async def _manager_only(self, interaction: discord.Interaction) -> bool:
        if not await is_manager(interaction, self.bot.db):
            await interaction.response.send_message('Only Manager+ and administrators can manage applications.', ephemeral=True)
            return False
        return True

    async def _reviewer_or_manager(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message('Server only.', ephemeral=True)
            return False
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        if is_reviewer_member(interaction.user, settings) or sensitive_manager(interaction.user, await load_config(self.bot.db, str(interaction.guild.id))):
            return True
        await interaction.response.send_message('Only authorised reviewers or managers can do that.', ephemeral=True)
        return False

    @app_commands.command(name='config', description='Show application system configuration and readiness')
    async def config(self, interaction: discord.Interaction):
        if not await self._manager_only(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        questions = await apps.list_questions(self.bot.db, interaction.guild.id, active_only=True)
        service = self.bot.get_cog('Applications')
        issues = service._config_issues(interaction.guild, settings) if service else ['Applications service is not loaded.']
        # async review-channel privacy check
        review_note = 'not checked'
        if service and settings.get('review_channel_id'):
            _, err = await service._safe_review_channel(interaction.guild, settings)
            review_note = 'private/ok' if not err else err
        embed = discord.Embed(title='Applications configuration', color=0x5865f2)
        embed.add_field(name='Status', value='Open' if settings.get('enabled') else 'Closed', inline=True)
        embed.add_field(name='Cooldown', value=f"{int(settings.get('cooldown_seconds') or 0)} seconds", inline=True)
        embed.add_field(name='Questions', value=str(len(questions)), inline=True)
        embed.add_field(name='Panel channel', value=_channel_text(settings.get('panel_channel_id')), inline=True)
        embed.add_field(name='Review channel', value=_channel_text(settings.get('review_channel_id')), inline=True)
        embed.add_field(name='Review privacy', value=_trim(review_note, 1024), inline=False)
        embed.add_field(name='Accepted archive', value=_channel_text(settings.get('accepted_channel_id')), inline=True)
        embed.add_field(name='Denied archive', value=_channel_text(settings.get('denied_channel_id')), inline=True)
        embed.add_field(name='Reviewer roles', value=_trim(_role_mentions(settings.get('reviewer_role_ids')), 1024), inline=False)
        embed.add_field(name='Accepted roles', value=_trim(_role_mentions(settings.get('accepted_role_ids')), 1024), inline=False)
        embed.add_field(name='Trigger onboarding on accept', value='Yes' if settings.get('trigger_onboarding') else 'No', inline=True)
        embed.add_field(name='Departure policy',value='Close open applications; preserve content' if settings.get('departure_policy')=='close_open' else 'Retain open applications',inline=True)
        embed.add_field(name='Panel message', value=str(settings.get('panel_message_id') or 'not posted'), inline=True)
        instructions = settings.get('instructions') or ''
        embed.add_field(name='Instructions', value=_trim(instructions, 1024) if instructions else '(none)', inline=False)
        if issues:
            embed.add_field(name='Readiness issues', value=_trim('\n'.join(f'- {i}' for i in issues[:10]), 1024), inline=False)
        else:
            embed.add_field(name='Readiness', value='Basic configuration looks ready. Still verify review-channel privacy and role hierarchy on the real server.', inline=False)
        await interaction.followup.send(embed=embed, view=ApplicationConfigView(self.bot), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='setup', description='Configure the staff application system')
    @app_commands.describe(
        panel_channel='Channel where the Apply panel is posted',
        review_channel='Private channel where applications are reviewed',
        accepted_archive_channel='Channel where accepted applications are archived',
        denied_archive_channel='Channel where denied applications are archived',
        reviewer_role='Reviewer role (use reviewer_role_2/3 for more)',
        reviewer_role_2='Additional reviewer role',
        reviewer_role_3='Additional reviewer role',
        accepted_role='Staff role granted on acceptance (required before opening)',
        accepted_role_2='Additional accepted role',
        accepted_role_3='Additional accepted role',
        cooldown_seconds='Cooldown before reapplying (seconds)',
        trigger_onboarding='Whether acceptance should trigger onboarding integration',
        departure_policy='Retain or close open applications when an applicant leaves the server',
        instructions='Instructions shown to applicants',
        clear_instructions='Clear instructions'
    )
    @app_commands.choices(departure_policy=[app_commands.Choice(name='Retain open applications',value='retain'),app_commands.Choice(name='Close open applications but retain content',value='close_open')])
    async def setup(self, interaction: discord.Interaction,
                    panel_channel: discord.TextChannel = None,
                    review_channel: discord.TextChannel = None,
                    accepted_archive_channel: discord.TextChannel = None,
                    denied_archive_channel: discord.TextChannel = None,
                    reviewer_role: discord.Role = None,
                    reviewer_role_2: discord.Role = None,
                    reviewer_role_3: discord.Role = None,
                    accepted_role: discord.Role = None,
                    accepted_role_2: discord.Role = None,
                    accepted_role_3: discord.Role = None,
                    cooldown_seconds: app_commands.Range[int, 0, 31536000] = None,
                    trigger_onboarding: bool = None,
                    departure_policy: app_commands.Choice[str] = None,
                    instructions: str = None,
                    clear_instructions: bool = False):
        if not await self._manager_only(interaction):
            return
        guild = interaction.guild
        assert guild
        # validate channels belong to guild and are text channels
        for label, ch in (('Panel channel', panel_channel), ('Review channel', review_channel), ('Accepted archive channel', accepted_archive_channel), ('Denied archive channel', denied_archive_channel)):
            if ch is not None and (not isinstance(ch, discord.TextChannel) or ch.guild.id != guild.id):
                return await interaction.response.send_message(f'{label} must be a text channel in this server.', ephemeral=True)
        # validate roles
        reviewer_roles = [r for r in (reviewer_role, reviewer_role_2, reviewer_role_3) if r is not None]
        accepted_roles = [r for r in (accepted_role, accepted_role_2, accepted_role_3) if r is not None]
        for label, roles in (('Reviewer role', reviewer_roles), ('Accepted role', accepted_roles)):
            for role in roles:
                if role.guild.id != guild.id or role.is_default():
                    return await interaction.response.send_message(f'{label} must be a real server role (not @everyone).', ephemeral=True)
                if role.managed:
                    return await interaction.response.send_message(f'{label} {role.mention} is managed and cannot be used.', ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        if accepted_roles:
            if guild.me is None:
                return await interaction.response.send_message('Bot member not available.', ephemeral=True)
            for role in accepted_roles:
                if role >= guild.me.top_role:
                    return await interaction.response.send_message(f'I cannot assign {role.mention} because it is above or equal to my top role.', ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        settings = await apps.ensure_settings(self.bot.db, guild.id)
        # review channel privacy pre-check before saving it as review channel
        if review_channel is not None:
            test_settings = dict(settings)
            if reviewer_roles:
                test_settings['reviewer_role_ids'] = [str(r.id) for r in reviewer_roles]
            service = self.bot.get_cog('Applications')
            cfg = await load_config(self.bot.db, str(guild.id))
            if service is None or not await safe_review_channel(guild, review_channel, cfg, test_settings):
                return await interaction.response.send_message('The selected review channel is not verifiably private to authorised reviewers/managers, or the bot cannot verify member visibility. Fix channel permissions and ensure Server Members intent is available.', ephemeral=True)

        updates = {}
        if panel_channel is not None: updates['panel_channel_id'] = str(panel_channel.id)
        if review_channel is not None: updates['review_channel_id'] = str(review_channel.id)
        if accepted_archive_channel is not None: updates['accepted_channel_id'] = str(accepted_archive_channel.id)
        if denied_archive_channel is not None: updates['denied_channel_id'] = str(denied_archive_channel.id)
        if reviewer_roles: updates['reviewer_role_ids'] = [str(r.id) for r in reviewer_roles]
        if accepted_roles: updates['accepted_role_ids'] = [str(r.id) for r in accepted_roles]
        if cooldown_seconds is not None: updates['cooldown_seconds'] = int(cooldown_seconds)
        if trigger_onboarding is not None: updates['trigger_onboarding'] = bool(trigger_onboarding)
        if departure_policy is not None: updates['departure_policy'] = departure_policy.value
        if clear_instructions: updates['instructions'] = ''
        elif instructions is not None: updates['instructions'] = instructions

        if not updates:
            return await interaction.response.send_message('No settings changed. Use /applications config to view current settings.', ephemeral=True)
        await apps.set_settings(self.bot.db, guild.id, **updates)
        await interaction.response.send_message('Application settings updated. Use /applications config to review readiness and /applications panel to post the panel.', ephemeral=True)

    async def _application_open_blockers(self,guild):
        settings=await apps.ensure_settings(self.bot.db,guild.id)
        service=self.bot.get_cog('Applications')
        if service is None:return ['Applications service is unavailable.']
        blockers=service._config_issues(guild,settings)
        if not settings.get('accepted_role_ids'):
            blockers.append('Configure at least one staff role to assign after acceptance.')
        if not settings.get('accepted_channel_id'):
            blockers.append('Configure a private accepted-application archive channel.')
        else:
            _,archive_error=await service._archive_channel(guild,settings.get('accepted_channel_id'),settings)
            if archive_error:blockers.append('Accepted-application archive: '+archive_error)
        if not settings.get('denied_channel_id'):
            blockers.append('Configure a private denied-application archive channel.')
        else:
            _,archive_error=await service._archive_channel(guild,settings.get('denied_channel_id'),settings)
            if archive_error:blockers.append('Denied-application archive: '+archive_error)
        if not await apps.list_questions(self.bot.db,guild.id,active_only=True):
            blockers.append('Configure at least one active application question.')
        review,review_error=await service._safe_review_channel(guild,settings)
        if review is None:blockers.append(review_error or 'Review channel privacy/access could not be verified.')
        panel=None
        if settings.get('panel_channel_id'):
            panel=guild.get_channel(int(settings['panel_channel_id']))
            if panel is None:
                try:panel=await guild.fetch_channel(int(settings['panel_channel_id']))
                except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):panel=None
        if not isinstance(panel,discord.TextChannel) or panel.guild.id!=guild.id:
            blockers.append('Configure a valid panel channel.')
        return list(dict.fromkeys(blockers))

    @app_commands.command(name='open', description='Open staff applications at any time')
    async def open_cmd(self, interaction: discord.Interaction):
        if not await self._manager_only(interaction):
            return
        await apps.set_settings(self.bot.db, interaction.guild.id, enabled=True)
        await interaction.response.send_message(
            'Application submissions are open. Post or repost the panel whenever you need; existing panels in the configured panel channel remain usable.',
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name='close', description='Close staff applications')
    async def close_cmd(self, interaction: discord.Interaction):
        if not await self._manager_only(interaction):
            return
        await apps.set_settings(self.bot.db, interaction.guild.id, enabled=False)
        await interaction.response.send_message('Staff applications are now closed.', ephemeral=True)

    @app_commands.command(name='panel', description='Post another application panel whenever needed')
    async def panel(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        if not await self._manager_only(interaction):
            return
        guild = interaction.guild
        settings = await apps.ensure_settings(self.bot.db, guild.id)
        target = channel
        if target is None and settings.get('panel_channel_id'):
            target = guild.get_channel(int(settings['panel_channel_id']))
            if target is None:
                try:
                    target = await guild.fetch_channel(int(settings['panel_channel_id']))
                except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError, ValueError, TypeError):
                    target = None
        if target is None:
            # A manager can post directly where they invoked the command; setup
            # is optional for sending a panel, but the destination must be text.
            target = interaction.channel
        if not isinstance(target, discord.TextChannel) or target.guild.id != guild.id:
            return await interaction.response.send_message('Choose a text channel in this server, provide one, or run the command in a text channel.', ephemeral=True)
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok, msg = await service.post_panel(guild, target, interaction.user.id)
        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name='resolve-panel', description='Review an unconfirmed application panel send')
    @app_commands.describe(message_id='ID of the matching bot panel after inspection', confirm_missing='Confirm you inspected the channel and the panel is missing', confirm_interrupted='Confirm all other bot instances are stopped and this send was interrupted')
    async def resolve_panel_cmd(self, interaction: discord.Interaction, message_id: str = None, confirm_missing: bool = False, confirm_interrupted: bool = False):
        if not await self._manager_only(interaction):
            return
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service unavailable.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await service.resolve_panel(interaction.guild, interaction.user.id, message_id=message_id, confirm_missing=confirm_missing, confirm_interrupted=confirm_interrupted)
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='review', description='Review a pending application in the private review channel')
    async def review(self, interaction: discord.Interaction, application_id: int):
        if not await self._reviewer_or_manager(interaction):
            return
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        if not await service._can_review_interaction(interaction, application_id):
            return await interaction.response.send_message('Use this command in the verified private review channel as an authorised reviewer.', ephemeral=True)
        app = await apps.get_application(self.bot.db, interaction.guild.id, application_id)
        if not app:
            return await interaction.response.send_message('Application not found.', ephemeral=True)
        if app.get('status') != 'pending':
            return await interaction.response.send_message('Only pending applications can be reviewed or decided.', ephemeral=True)
        embed = application_embed(app, guild=interaction.guild)
        await interaction.response.send_message(
            embed=embed,
            view=ApplicationCommandReviewView(self.bot, interaction.guild.id, application_id),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name='view', description='View a staff application (private)')
    async def view(self, interaction: discord.Interaction, application_id: int):
        if not await self._reviewer_or_manager(interaction):
            return
        app = await apps.get_application(self.bot.db, interaction.guild.id, application_id)
        if not app:
            return await interaction.response.send_message('Application not found.', ephemeral=True)
        embed = application_embed(app, guild=interaction.guild)
        # show role intent status
        intents = await self.bot.db.fetchall('SELECT role_id,state,error FROM staff_app_role_intents WHERE guild_id=? AND application_id=? ORDER BY role_id', (str(interaction.guild.id), int(application_id)))
        if intents:
            lines = []
            for it in intents[:10]:
                extra = f" ({it['error']})" if it['error'] else ''
                lines.append(f"<@&{it['role_id']}>: {it['state']}{extra}")
            embed.add_field(name='Role assignment', value=_trim('\n'.join(lines), 1024), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='stats', description='Show application counts')
    async def stats(self, interaction: discord.Interaction):
        if not await self._reviewer_or_manager(interaction):
            return
        counts = await apps.stats(self.bot.db, interaction.guild.id)
        embed = discord.Embed(title='Application stats', color=0x5865f2)
        for key in ('pending', 'information_requested', 'accepted', 'denied', 'departed', 'draft', 'total'):
            embed.add_field(name=key.replace('_', ' ').title(), value=str(counts.get(key, 0)), inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name='retry-roles', description='Retry pending/failed accepted-application role assignments')
    async def retry_roles(self, interaction: discord.Interaction, application_id: int):
        if not await self._manager_only(interaction):
            return
        app = await apps.get_application(self.bot.db, interaction.guild.id, application_id)
        if not app:
            return await interaction.response.send_message('Application not found.', ephemeral=True)
        if app.get('status') != 'accepted':
            return await interaction.response.send_message('Only accepted applications can have roles applied.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        service = self.bot.get_cog('Applications')
        result = await service.apply_role_intents_for_application(interaction.guild, application_id, retry_failed=True)
        await interaction.followup.send(f'Role reconciliation result: {result}. Uncertain or interrupted operations require explicit review.', ephemeral=True)

    @app_commands.command(name='integration-status',description='Inspect optional onboarding handoff states')
    async def integration_status(self,interaction:discord.Interaction):
        if not await self._manager_only(interaction):return
        rows=await self.bot.db.fetchall("SELECT i.application_id,i.user_id,i.state,i.updated_at,i.last_error FROM staff_app_onboarding_intents i WHERE i.guild_id=? ORDER BY i.updated_at DESC LIMIT 15",(str(interaction.guild.id),))
        if not rows:return await interaction.response.send_message('No application-to-onboarding handoffs are recorded.',ephemeral=True)
        lines=[]
        for row in rows:
            event=await self.bot.db.fetchone("SELECT kind FROM staff_app_events WHERE guild_id=? AND application_id=? AND kind LIKE 'onboarding_trigger_%' ORDER BY id DESC LIMIT 1",(str(interaction.guild.id),row['application_id']))
            detail=f" · {event['kind']}" if event else ''
            if row['last_error']:detail+=' · '+row['last_error'][:180]
            lines.append(f"Application #{row['application_id']} · <@{row['user_id']}> · {row['state']}{detail}")
        await interaction.response.send_message('\n'.join(lines)[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='retry-onboarding',description='Requeue a skipped onboarding handoff after fixing readiness')
    async def retry_onboarding(self,interaction:discord.Interaction,application_id:int):
        if not await self._manager_only(interaction):return
        changed=await apps.retry_onboarding_intent(self.bot.db,interaction.guild.id,application_id,interaction.user.id)
        await interaction.response.send_message('Handoff requeued. It will be rechecked against current onboarding settings and member roles.' if changed else 'No skipped handoff for an accepted application was found; nothing changed.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='decide', description='Decide an application (fallback when review message is unavailable)')
    @app_commands.choices(decision=[app_commands.Choice(name='Accept', value='accepted'), app_commands.Choice(name='Deny', value='denied')])
    async def decide_cmd(self, interaction: discord.Interaction, application_id: int, decision: app_commands.Choice[str], reason: str):
        # must be reviewer/manager and we still require private review context.
        if not await self._reviewer_or_manager(interaction):
            return
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        if not isinstance(interaction.channel, discord.TextChannel) or not await safe_review_channel(interaction.guild, interaction.channel, cfg, settings):
            return await interaction.response.send_message('Use this in the verified private review channel.', ephemeral=True)
        # reuse same handler by faking the checks: _can_review_interaction will pass if in verified review channel
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        # Build a fake interaction-like path: call handle_decision which rechecks.
        # handle_decision will respond to interaction.
        # But handle_decision checks message ownership only when interaction.message exists; slash command has no message.
        await service.handle_decision(interaction, application_id, decision.value, reason)

    @app_commands.command(name='request-info', description='Request more information for a pending application (fallback)')
    async def request_info_cmd(self, interaction: discord.Interaction, application_id: int, note: str):
        if not await self._reviewer_or_manager(interaction):
            return
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        cfg = await load_config(self.bot.db, str(interaction.guild.id))
        if not isinstance(interaction.channel, discord.TextChannel) or not await safe_review_channel(interaction.guild, interaction.channel, cfg, settings):
            return await interaction.response.send_message('Use this in the verified private review channel.', ephemeral=True)
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service is unavailable.', ephemeral=True)
        await service.handle_request_info(interaction, application_id, note)

    @app_commands.command(name='list', description='List pending applications and elapsed review time')
    async def list_cmd(self, interaction: discord.Interaction):
        if not await self._reviewer_or_manager(interaction):
            return
        rows = await apps.list_applications(self.bot.db, interaction.guild.id, status='pending', limit=15)
        if not rows:
            return await interaction.response.send_message('There are no pending applications.', ephemeral=True)
        embed = discord.Embed(title='Pending applications', color=0x5865f2)
        for app in rows:
            submitted_at = app.get('submitted_at')
            elapsed = _elapsed_text(submitted_at)
            submitted = f"\nSubmitted <t:{int(submitted_at)}:R>" if submitted_at else ''
            embed.add_field(
                name=f"Application #{app['id']} · pending",
                value=f"Applicant: <@{app['user_id']}> (`{app['user_id']}`)\nElapsed: **{elapsed}**{submitted}",
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='history', description='Review recent completed staff applications')
    @app_commands.choices(status=[
        app_commands.Choice(name='Accepted', value='accepted'),
        app_commands.Choice(name='Denied', value='denied'),
        app_commands.Choice(name='Departed', value='departed'),
    ])
    async def history(self, interaction: discord.Interaction, status: app_commands.Choice[str] = None):
        if not await self._reviewer_or_manager(interaction):
            return
        # This view intentionally includes outcome metadata only, never application answers.
        rows = await apps.list_application_history(
            self.bot.db, interaction.guild.id,
            status=status.value if status else None, limit=15,
        )
        if not rows:
            label = f" with status **{status.name.lower()}**" if status else ''
            return await interaction.response.send_message(f'No completed applications{label} found.', ephemeral=True)
        embed = discord.Embed(title='Recent completed applications', color=0x5865f2)
        if status:
            embed.description = f"Filtered to **{status.name.lower()}** applications."
        for row in rows:
            submitted_at = row.get('submitted_at')
            updated_at = row.get('updated_at')
            details = [f"Applicant ID: `{_trim(row.get('user_id'), 32)}`"]
            if submitted_at:
                details.append(f"Submitted <t:{int(submitted_at)}:R>")
            if updated_at:
                details.append(f"Last updated <t:{int(updated_at)}:R>")
            embed.add_field(
                name=f"Application #{row['id']} · {row['status'].replace('_', ' ')}",
                value='\n'.join(details), inline=False,
            )
        await interaction.response.send_message(
            embed=embed, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name='repost-review', description='Re-post a pending application review message to the configured review channel')
    async def repost_review(self, interaction: discord.Interaction, application_id: int):
        if not await self._manager_only(interaction):
            return
        app = await apps.get_application(self.bot.db, interaction.guild.id, application_id)
        if not app:
            return await interaction.response.send_message('Application not found.', ephemeral=True)
        if app.get('status') not in ('pending', 'information_requested'):
            return await interaction.response.send_message('Only pending/information-requested applications can have an active review message.', ephemeral=True)
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service unavailable.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        posted, error = await service._post_application_message(interaction.guild, app, settings, 'review', interaction.user.id)
        await interaction.followup.send('Review message posted.' if posted else (error or 'Review message not posted.'), ephemeral=True)

    @app_commands.command(name='delivery-status', description='Inspect application message delivery operations')
    async def delivery_status(self, interaction: discord.Interaction, application_id: int):
        if not await self._manager_only(interaction):
            return
        rows = await self.bot.db.fetchall("SELECT kind,destination_id,state,message_id,updated_at FROM staff_app_message_intents WHERE guild_id=? AND subject_id=? AND kind IN ('review','archive') ORDER BY id DESC LIMIT 10", (str(interaction.guild.id), str(application_id)))
        if not rows:
            return await interaction.response.send_message('No delivery operations recorded for this application.', ephemeral=True)
        text = '\n'.join(f"{r['kind']}: {r['state']} · channel {r['destination_id']} · message {r['message_id'] or 'unknown'}" for r in rows)
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-delivery', description='Resolve an unconfirmed private application message')
    @app_commands.choices(kind=[app_commands.Choice(name='Review', value='review'), app_commands.Choice(name='Archive', value='archive')])
    @app_commands.describe(message_id='ID of the inspected matching bot message', confirm_missing='Confirm you inspected the destination and the message is missing', confirm_interrupted='Confirm all other bot instances are stopped and this send was interrupted')
    async def resolve_delivery(self, interaction: discord.Interaction, application_id: int, kind: app_commands.Choice[str], message_id: str = None, confirm_missing: bool = False, confirm_interrupted: bool = False):
        if not await self._manager_only(interaction):
            return
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service unavailable.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await service.resolve_application_message(interaction.guild, application_id, kind.value, interaction.user.id, message_id=message_id, confirm_missing=confirm_missing, confirm_interrupted=confirm_interrupted)
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='post-archive', description='Post a missing application decision archive')
    async def post_archive(self, interaction: discord.Interaction, application_id: int):
        if not await self._manager_only(interaction):
            return
        app = await apps.get_application(self.bot.db, interaction.guild.id, application_id)
        if not app or app['status'] not in ('accepted', 'denied'):
            return await interaction.response.send_message('A decided application is required.', ephemeral=True)
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service unavailable.', ephemeral=True)
        settings = await apps.ensure_settings(self.bot.db, interaction.guild.id)
        await interaction.response.defer(ephemeral=True, thinking=True)
        posted, error = await service._post_application_message(interaction.guild, app, settings, 'archive', interaction.user.id)
        await interaction.followup.send('Archive posted.' if posted else (error or 'Archive not posted.'), ephemeral=True)

    @app_commands.command(name='dm-status', description='Inspect applicant DM delivery states')
    async def dm_status(self, interaction: discord.Interaction, application_id: int):
        if not await self._manager_only(interaction):
            return
        rows = await self.bot.db.fetchall('SELECT id,kind,state FROM staff_app_dm_outbox WHERE guild_id=? AND application_id=? ORDER BY id DESC LIMIT 15', (str(interaction.guild.id), application_id))
        text = '\n'.join(f"#{r['id']} · {r['kind']} · {r['state']}" for r in rows) or 'No notification records.'
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-dm', description='Review an application notification delivery')
    @app_commands.choices(action=[app_commands.Choice(name='Retry definite failure', value='retry_failed'), app_commands.Choice(name='Mark manually resolved', value='mark_resolved')])
    @app_commands.describe(confirm_interrupted='Confirm other bot instances are stopped and a sending operation was interrupted')
    async def resolve_dm(self, interaction: discord.Interaction, delivery_id: int, action: app_commands.Choice[str], confirm_interrupted: bool = False):
        if not await self._manager_only(interaction):
            return
        from core.application_dm_delivery import resolve
        changed = await resolve(self.bot.db, interaction.guild.id, delivery_id, interaction.user.id, action.value, confirm_interrupted=confirm_interrupted)
        await interaction.response.send_message('Delivery state updated. Ambiguous sends are not retried automatically.' if changed else 'State or confirmation did not permit that action; inspect delivery status first.', ephemeral=True)

    @app_commands.command(name='role-status', description='Inspect acceptance role assignment states')
    async def role_status(self, interaction: discord.Interaction, application_id: int):
        if not await self._manager_only(interaction):
            return
        rows = await self.bot.db.fetchall('SELECT role_id,state,error FROM staff_app_role_intents WHERE guild_id=? AND application_id=? ORDER BY role_id', (str(interaction.guild.id), application_id))
        if not rows:
            return await interaction.response.send_message('No acceptance role assignments recorded.', ephemeral=True)
        summary = await self.bot.db.fetchone('SELECT role_apply_state,role_apply_error FROM staff_applications WHERE guild_id=? AND id=?', (str(interaction.guild.id), application_id))
        text = '\n'.join(f"<@&{r['role_id']}> · {r['state']}" + (f" · {r['error']}" if r['error'] else '') for r in rows)
        if summary:
            text = f"Overall: {summary['role_apply_state']}\n" + text
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-role', description='Reconcile or explicitly retry an acceptance role assignment')
    @app_commands.describe(retry_if_missing='Explicitly queue a retry after verifying the role is absent; required for a definite failure', confirm_interrupted='Confirm other bot instances are stopped and the assignment was interrupted')
    async def resolve_role(self, interaction: discord.Interaction, application_id: int, role: discord.Role, retry_if_missing: bool = False, confirm_interrupted: bool = False):
        if not await self._manager_only(interaction):
            return
        service = self.bot.get_cog('Applications')
        if service is None:
            return await interaction.response.send_message('Application service unavailable.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await service.resolve_role_intent(interaction.guild, application_id, role.id, interaction.user.id, retry_if_missing=retry_if_missing, confirm_interrupted=confirm_interrupted)
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
