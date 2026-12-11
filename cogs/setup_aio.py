"""Non-destructive, administrator-only ticket and logging setup."""
import logging
import discord
from core.checks import can_manage_exact_config, manager_plus_roles
from core.config_store import load_config, save_config
from cogs.ticket_categories import report_destination_safe
from cogs.suggestions import review_channel_safe

log = logging.getLogger('config.aio')

async def setup_aio(cog, interaction):
    guild = interaction.guild
    if guild is None or not await can_manage_exact_config(cog.bot, interaction):
        return await interaction.response.send_message('Only the configured Manager role or a server owner/administrator can run setup.', ephemeral=True)
    cfg = await load_config(cog.db, str(guild.id))
    managers = manager_plus_roles(guild, cfg)
    if not managers:
        return await interaction.response.send_message('First configure at least one valid Manager role in `/config roles`. Then run `/config aio` again.', ephemeral=True)
    if guild.me is None:
        return await interaction.response.send_message('I cannot determine my server permissions. Restart the bot and try again.', ephemeral=True)
    await interaction.response.defer(ephemeral=True, thinking=True)
    created, reused, warnings = [], [], []
    channels = cfg['channels']
    def existing(key, cls):
        try:
            item = guild.get_channel(int(channels[key])) if channels.get(key) else None
            return item if isinstance(item, cls) else None
        except (ValueError, TypeError):
            return None
    async def save(key, item):
        channels[key] = str(item.id)
        await save_config(cog.db, str(guild.id), cfg)
    def private_overwrites(roles):
        result = {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True, embed_links=True, attach_files=True)}
        for role in roles:
            result[role] = discord.PermissionOverwrite(view_channel=True, read_message_history=True, send_messages=True)
        if len(result) > 100:
            raise ValueError('Too many configured Manager+/staff roles for Discord category overwrites.')
        return result
    try:
        general = existing('general_ticket_category_id', discord.CategoryChannel)
        reports = existing('staff_report_category_id', discord.CategoryChannel)
        if reports and general and reports.id == general.id:
            warnings.append('Replaced the shared report category setting; existing channels were not moved.')
            reports = None
        if reports and not report_destination_safe(guild, reports, cfg):
            warnings.append('Replaced the unsafe report category setting with a new private category; existing channels were not changed.')
            reports = None
        support_roles = list(managers)
        for rid in cfg['roles']['staff_team_role_ids'] + cfg['roles']['high_staff_role_ids'] + cfg['roles']['ticket_manager_role_ids']:
            role = guild.get_role(int(rid))
            if role and role not in support_roles: support_roles.append(role)
        if general:
            reused.append(general.name)
        else:
            general = await guild.create_category('Support Tickets', overwrites=private_overwrites(support_roles), reason='Ticket bot setup')
            await save('general_ticket_category_id', general); created.append(general.name)
        if reports:
            reused.append(reports.name)
        else:
            reports = await guild.create_category('Staff Reports', overwrites=private_overwrites(managers), reason='Ticket bot setup')
            await save('staff_report_category_id', reports); created.append(reports.name)
        winner_category = existing('winner_ticket_category_id', discord.CategoryChannel)
        if winner_category and winner_category.id in (general.id, reports.id):
            warnings.append('Replaced the shared giveaway winner category setting; existing channels were not moved.')
            winner_category = None
        if winner_category:
            reused.append(winner_category.name)
        else:
            winner_category = await guild.create_category('Giveaway Winner Tickets', overwrites=private_overwrites(support_roles), reason='Ticket bot setup')
            await save('winner_ticket_category_id',winner_category); created.append(winner_category.name)
        panel_keys = [('general_panel_channel_id','open-a-ticket','panel_message_general'),('staff_panel_channel_id','report-staff','panel_message_staff')]
        missing_panel = any(existing(key, discord.TextChannel) is None for key, _, _ in panel_keys) or existing('suggestions_channel_id', discord.TextChannel) is None
        if missing_panel:
            panels = existing('aio_panel_category_id', discord.CategoryChannel)
            if panels is None:
                panels = await guild.create_category('Ticket Panels', overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=True, read_message_history=True, send_messages=False), guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, embed_links=True)}, reason='Ticket bot setup')
                await save('aio_panel_category_id', panels); created.append(panels.name)
        for key, name, message_key in panel_keys:
            current = existing(key, discord.TextChannel)
            if current:
                reused.append(current.name)
            else:
                current = await guild.create_text_channel(name, category=panels, reason='Ticket bot setup')
                cfg['tickets'][message_key] = None
                await save(key,current); created.append(current.name)
        suggestions = existing('suggestions_channel_id', discord.TextChannel)
        if suggestions:
            reused.append(suggestions.name)
        else:
            suggestions = await guild.create_text_channel('suggestions', category=panels, reason='Ticket bot setup')
            await save('suggestions_channel_id', suggestions); created.append(suggestions.name)
        log_keys = [('ticket_log_channel_id','ticket-logs'),('ticket_created_log_channel_id','ticket-created-logs'),('giveaway_log_channel_id','giveaway-logs'),('winner_ticket_log_channel_id','winner-ticket-logs'),('transcript_channel_id','ticket-transcripts')]
        review = existing('suggestions_review_channel_id', discord.TextChannel)
        if review and (review.id == suggestions.id or not review_channel_safe(guild,review,cfg)):
            warnings.append('Replaced the unsafe suggestion review channel setting; the old channel was not changed.')
            review = None
        def missing_log(key):
            current = existing(key, discord.TextChannel)
            return current is None or (key == 'ticket_created_log_channel_id' and str(current.id) == str(channels.get('ticket_log_channel_id'))) or (key == 'winner_ticket_log_channel_id' and str(current.id) == str(channels.get('giveaway_log_channel_id')))
        if review is None or any(missing_log(key) for key, _ in log_keys):
            logs = existing('aio_log_category_id', discord.CategoryChannel)
            if logs is not None and logs.permissions_for(guild.default_role).view_channel:
                warnings.append('Created a new private log category because the old setup category is public; existing channels were not changed.')
                logs = None
            if logs is None:
                logs = await guild.create_category('Private Bot Logs', overwrites=private_overwrites(managers), reason='Ticket bot setup')
                await save('aio_log_category_id', logs); created.append(logs.name)
        if review:
            reused.append(review.name)
        else:
            review = await guild.create_text_channel('suggestion-review', category=logs, overwrites=private_overwrites(managers), reason='Ticket bot setup')
            await save('suggestions_review_channel_id',review); created.append(review.name)
        for key, name in log_keys:
            current = existing(key, discord.TextChannel)
            if current and not missing_log(key):
                reused.append(current.name)
                warnings.append(f'Review access to existing #{current.name}.')
            else:
                if current:
                    warnings.append(f'Created a separate {name} channel; the old channel was not changed.')
                current = await guild.create_text_channel(name, category=logs, reason='Ticket bot setup')
                await save(key,current); created.append(current.name)
        await cog.bot.refresh_panels(guild.id)
        cfg = await load_config(cog.db, str(guild.id))
        if not cfg['tickets'].get('panel_message_general') or not cfg['tickets'].get('panel_message_staff'):
            warnings.append('One or both panels could not be posted. Check bot channel permissions and use /ticket panel.')
    except (discord.HTTPException, ValueError) as exc:
        log.exception('AIO setup only partially completed')
        return await interaction.followup.send(f'Setup stopped: {exc}. Earlier successful settings were saved; check permissions and run it again. Created: {", ".join(created) or "none"}.', ephemeral=True)
    msg = 'Ticket and log setup completed.\nCreated: ' + (', '.join(created) or 'none') + '\nReused: ' + (', '.join(reused) or 'none')
    msg += '\nNo giveaway announcement channel was created. Review Discord category, log and transcript permissions; administrators bypass restrictions.'
    if warnings: msg += '\n' + ' '.join(warnings)
    await interaction.followup.send(msg[:1900], ephemeral=True)
