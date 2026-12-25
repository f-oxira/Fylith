"""Read-only configuration health check; this is not a security audit."""
import asyncio
import discord
from core.checks import can_manage_exact_config, manager_plus_roles
from core.config_store import load_config
from cogs.ticket_categories import report_destination_safe
from cogs.suggestions import review_channel_safe


async def additional_feature_inventory(cog,guild,cfg):
    """Concise, read-only readiness status for the newly integrated staff workflows."""
    db=cog.db;results=[]

    def resource(channel_id,expected,permissions=('view_channel','send_messages','read_message_history','embed_links')):
        if not channel_id:return False
        try:channel=guild.get_channel(int(channel_id))
        except (ValueError,TypeError):return False
        if not isinstance(channel,expected) or channel.guild.id!=guild.id:return False
        if guild.me:
            actual=channel.permissions_for(guild.me)
            if any(not getattr(actual,name,False) for name in permissions):return False
        else:return False
        return True

    managers=manager_plus_roles(guild,cfg)
    staff_roles=[guild.get_role(int(rid)) for rid in cfg['roles'].get('staff_team_role_ids',[]) if str(rid).isdigit()]
    results.append('Roles/permissions: '+('READY' if managers and staff_roles and all(staff_roles) else 'NEEDS ATTENTION (configure valid Manager+ and Staff Team roles)'))

    ticket_resources=(('general_panel_channel_id',discord.TextChannel),('staff_panel_channel_id',discord.TextChannel),
                      ('general_ticket_category_id',discord.CategoryChannel),('staff_report_category_id',discord.CategoryChannel),
                      ('ticket_log_channel_id',discord.TextChannel),('ticket_created_log_channel_id',discord.TextChannel),('transcript_channel_id',discord.TextChannel))
    ticket_ok=all(resource(cfg['channels'].get(key),kind,('view_channel','send_messages','read_message_history') if key.endswith('category_id') else ('view_channel','send_messages','read_message_history','embed_links')) for key,kind in ticket_resources)
    results.append('Tickets: '+('CONFIGURED (confirm privacy/recovery with /config check)' if ticket_ok else 'NEEDS ATTENTION (panel/category/log resources or bot permissions)'))

    giveaway_resources=(('giveaway_announcement_channel_id',discord.TextChannel),('giveaway_log_channel_id',discord.TextChannel),('winner_ticket_log_channel_id',discord.TextChannel),('winner_ticket_category_id',discord.CategoryChannel))
    giveaway_ok=all(resource(cfg['channels'].get(key),kind,('view_channel','send_messages','read_message_history') if kind is discord.CategoryChannel else ('view_channel','send_messages','read_message_history','embed_links')) for key,kind in giveaway_resources)
    results.append('Giveaways: '+('CONFIGURED (review winner-ticket privacy and pending jobs)' if giveaway_ok else 'NEEDS ATTENTION (announcement/log/winner resources or permissions)'))

    suggestion=cfg['channels'].get('suggestions_channel_id');suggestion_review=cfg['channels'].get('suggestions_review_channel_id')
    suggestion_ok=resource(suggestion,discord.TextChannel) and resource(suggestion_review,discord.TextChannel)
    if suggestion_ok:
        review=guild.get_channel(int(suggestion_review))
        suggestion_ok=review_channel_safe(guild,review,cfg)
    results.append('Suggestions: '+('REVIEW CHANNEL VERIFIED' if suggestion_ok else 'NEEDS ATTENTION (channels, permissions or review privacy)'))

    moderation=await db.fetchone('SELECT log_channel_id FROM moderation_settings WHERE guild_id=?',(str(guild.id),))
    mod_permissions=await db.fetchall('SELECT action,role_id FROM moderation_permissions WHERE guild_id=?',(str(guild.id),))
    action_map={row['action']:row['role_id'] for row in mod_permissions}
    actions=('mute','unmute','warn','kick','ban','purge')
    actions_ok=all(str(action_map.get(action,'')).isdigit() and guild.get_role(int(action_map[action])) for action in actions)
    mod_log_ok=bool(moderation and resource(moderation['log_channel_id'],discord.TextChannel))
    results.append('Moderation: '+('CONFIGURED (manually verify sensitive log privacy)' if actions_ok and mod_log_ok else 'NEEDS ATTENTION (per-action roles and log channel)'))

    strike=await db.fetchone('SELECT log_channel_id FROM strike_settings WHERE guild_id=?',(str(guild.id),))
    results.append('Strikes: '+('CONFIGURED (review strike log access and role permissions)' if strike and resource(strike['log_channel_id'],discord.TextChannel) else 'NEEDS ATTENTION (strike log channel or permissions)'))

    loa_public=await db.fetchone('SELECT channel_id FROM loa_settings WHERE guild_id=?',(str(guild.id),))
    loa_review=await db.fetchone('SELECT channel_id FROM loa_decision_settings WHERE guild_id=?',(str(guild.id),))
    loa_ok=bool(loa_public and resource(loa_public['channel_id'],discord.TextChannel) and loa_review and resource(loa_review['channel_id'],discord.TextChannel))
    results.append('Leave of absence: '+('CHANNELS CONFIGURED (verify decision-channel privacy)' if loa_ok else 'NEEDS ATTENTION (application and decision channels)'))
    results.append('Events: PER-EVENT SETUP (verify event channel and role when creating each event)')

    from core import applications as apps
    app_settings=await apps.get_settings(db,guild.id)
    if not app_settings:
        results.append('Applications: NOT CONFIGURED')
    elif not app_settings.get('enabled'):
        results.append('Applications: CLOSED (safe default; configure as needed and use /applications open whenever you want)')
    else:
        service=cog.bot.get_cog('Applications')
        if service is None:results.append('Applications: BLOCKED (service is not loaded)')
        else:
            try:blockers=await service._application_open_blockers(guild)
            except Exception:
                blockers=['Operational checks could not be completed; review /applications config.']
            results.append('Applications: READY' if not blockers else 'Applications: NEEDS ATTENTION — '+'; '.join(blockers[:2]))

    from cogs.staff_onboarding_commands import onboarding_readiness_report
    onboarding_label,onboarding_checks,onboarding_blockers=await onboarding_readiness_report(cog.bot,db,guild)
    onboarding_line='Onboarding: '+onboarding_label
    if onboarding_blockers:onboarding_line+=' — '+'; '.join(onboarding_blockers[:2])
    elif onboarding_checks:onboarding_line+=' — '+onboarding_checks[0]
    results.append(onboarding_line[:950])

    appeal=await db.fetchone('SELECT channel_id FROM private_strike_settings WHERE guild_id=?',(str(guild.id),))
    if not appeal or not appeal['channel_id']:
        results.append('Private strike appeals: NOT CONFIGURED')
    else:
        channel=guild.get_channel(int(appeal['channel_id']))
        if channel is None:
            try:channel=await guild.fetch_channel(int(appeal['channel_id']))
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError):channel=None
        from cogs.private_strikes import safe_review_channel
        if channel is None or not await safe_review_channel(guild,channel,cfg):
            results.append('Private strike appeals: NEEDS ATTENTION (review channel privacy/access not verified)')
        else:results.append('Private strike appeals: REVIEW CHANNEL VERIFIED')
    return results


async def check_setup(cog, interaction):
    guild=interaction.guild
    if guild is None or not await can_manage_exact_config(cog.bot,interaction):
        return await interaction.response.send_message('Only the configured Manager role or a server owner/administrator can inspect setup.',ephemeral=True)
    await interaction.response.defer(ephemeral=True,thinking=True)
    cfg=await load_config(cog.db,str(guild.id)); issues=[]; ok=[]
    managers=manager_plus_roles(guild,cfg)
    if not managers: issues.append('No valid Manager role configured in /config roles.')
    else: ok.append(f'{len(managers)} Manager+ role(s), including higher roles.')
    if not cfg['roles']['staff_team_role_ids']: issues.append('No Staff Team role configured.')
    for key, ids in cfg['roles'].items():
        for rid in ids:
            try: role=guild.get_role(int(rid))
            except (ValueError,TypeError): role=None
            if role is None: issues.append(f'Missing role ID {rid} in {key}.')
    if not cog.bot.intents.members: issues.append('Server Members intent is disabled in bot code.')
    else: ok.append('Server Members intent requested; verify it is also enabled in the Developer Portal.')
    if not guild.me or not guild.me.guild_permissions.manage_channels: issues.append('Bot lacks server-level Manage Channels.')
    categories={}
    for key in ('general_ticket_category_id','staff_report_category_id'):
        value=cfg['channels'].get(key)
        try: ch=guild.get_channel(int(value)) if value else None
        except (ValueError,TypeError): ch=None
        if not isinstance(ch,discord.CategoryChannel): issues.append(f'{key} is not configured or the category is missing.')
        else: categories[key]=ch; ok.append(f'{key}: {ch.name}')
    creation_log=cfg['channels'].get('ticket_created_log_channel_id')
    if creation_log and str(creation_log)==str(cfg['channels'].get('ticket_log_channel_id')):
        issues.append('Ticket creation and closure logs must use separate channels.')
    winner_log=cfg['channels'].get('winner_ticket_log_channel_id')
    if winner_log and str(winner_log)==str(cfg['channels'].get('giveaway_log_channel_id')):
        issues.append('Winner ticket and giveaway logs must use separate channels.')
    general=categories.get('general_ticket_category_id'); report=categories.get('staff_report_category_id')
    if general and report and general.id==report.id: issues.append('Support and report categories must be separate.')
    if report and not report_destination_safe(guild,report,cfg): issues.append('Report category is visible to everyone or a configured non-manager staff role, or is shared with support.')
    for key in ('general_panel_channel_id','staff_panel_channel_id','ticket_log_channel_id','ticket_created_log_channel_id','giveaway_log_channel_id','winner_ticket_log_channel_id','transcript_channel_id','suggestions_channel_id','suggestions_review_channel_id'):
        value=cfg['channels'].get(key)
        try: channel=guild.get_channel(int(value)) if value else None
        except (ValueError,TypeError): channel=None
        if not isinstance(channel,discord.TextChannel):
            issues.append(f'{key} is not configured or the channel is missing.')
            continue
        if guild.me:
            permissions=channel.permissions_for(guild.me)
            missing=[name for name in ('view_channel','send_messages','read_message_history','embed_links') if not getattr(permissions,name,False)]
            if missing: issues.append(f'#{channel.name}: bot missing {", ".join(missing)}.')
        if key == 'suggestions_review_channel_id' and not review_channel_safe(guild,channel,cfg): issues.append(f'#{channel.name} is not private to Manager+; review its permissions.')
        if key in ('ticket_log_channel_id','ticket_created_log_channel_id','winner_ticket_log_channel_id','transcript_channel_id') and channel.permissions_for(guild.default_role).view_channel:
            issues.append(f'#{channel.name} is visible to everyone; review sensitive ticket information.')
    embed=discord.Embed(title='Bot setup check',description='Read-only checks. Manually review all roles, member-specific overwrites and log/transcript access; administrators bypass channel restrictions.',color=0xe67e22 if issues else 0x2ecc71)
    embed.add_field(name='Needs attention',value=('\n'.join('• '+x for x in issues) or 'No issues found in these checks.')[:1024],inline=False)
    embed.add_field(name='Checks passed',value=('\n'.join('• '+x for x in ok) or 'None.')[:1024],inline=False)
    workflow_lines=await additional_feature_inventory(cog,guild,cfg)
    groups=[];current=[]
    for line in workflow_lines:
        candidate='\n'.join(current+['• '+line])
        if current and len(candidate)>1000:
            groups.append('\n'.join(current));current=[]
        current.append('• '+line)
    if current:groups.append('\n'.join(current))
    for index,group in enumerate(groups or ['No workflow data.']):
        embed.add_field(name='Staff workflow readiness' if index==0 else 'Staff workflow readiness (continued)',value=group,inline=False)
    if any(('NEEDS ATTENTION' in line or 'NOT CONFIGURED' in line or 'BLOCKED' in line or 'DISABLED OR NOT BASELINED' in line) for line in workflow_lines):
        embed.color=0xe67e22
    await interaction.followup.send(embed=embed,ephemeral=True)
