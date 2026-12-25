"""Confirmed, create-only configuration update with durable create intents.

Existing IDs, channel messages, overwrites and positions are never modified.
Uncertain Discord creates are blocked until explicitly investigated.
"""
import asyncio
import json
import logging
import re
import discord
from discord import ui
from discord.channel import _guild_channel_factory
from core.checks import can_manage_exact_config,manager_plus_roles
from core.config_store import load_config
from core.database import now_iso
from core.interaction_errors import SafeView

log=logging.getLogger('config.aio_update')
SPECS=(
 ('general_ticket_category_id','Support Tickets','category',None,'support'),
 ('staff_report_category_id','Staff Reports','category',None,'private'),
 ('winner_ticket_category_id','Giveaway Winner Tickets','category',None,'support'),
 ('aio_panel_category_id','Ticket Panels','category',None,'public'),
 ('aio_log_category_id','Private Bot Logs','category',None,'private'),
 ('general_panel_channel_id','open-a-ticket','text','aio_panel_category_id',None),
 ('staff_panel_channel_id','report-staff','text','aio_panel_category_id',None),
 ('suggestions_channel_id','suggestions','text','aio_panel_category_id',None),
 ('giveaway_announcement_channel_id','giveaway-announcements','text','aio_panel_category_id',None),
 ('ticket_log_channel_id','ticket-logs','text','aio_log_category_id',None),
 ('ticket_created_log_channel_id','ticket-created-logs','text','aio_log_category_id',None),
 ('giveaway_log_channel_id','giveaway-logs','text','aio_log_category_id',None),
 ('winner_ticket_log_channel_id','winner-ticket-logs','text','aio_log_category_id',None),
 ('transcript_channel_id','ticket-transcripts','text','aio_log_category_id',None),
 ('suggestions_review_channel_id','suggestion-review','text','aio_log_category_id',None),
 ('health_manager_channel_id','manager-health-alerts','text','aio_log_category_id',None),
 ('staff_onboarding_panel_channel_id','staff-onboarding','text','aio_panel_category_id',None),
 ('staff_onboarding_audit_channel_id','staff-onboarding-audit','text','aio_log_category_id',None),
 ('application_panel_channel_id','staff-applications','text','aio_panel_category_id',None),
 ('application_review_channel_id','application-review','text','aio_log_category_id',None),
 ('application_accepted_channel_id','applications-accepted','text','aio_log_category_id',None),
 ('application_denied_channel_id','applications-denied','text','aio_log_category_id',None),
 ('strike_log_channel_id','strike-logs','text','aio_log_category_id',None),
 ('private_strike_review_channel_id','strike-appeal-review','text','aio_log_category_id',None),
)


def actor_can_create(interaction):
    p=getattr(interaction.user,'guild_permissions',None)
    return bool(p and (p.manage_channels or p.administrator)) or interaction.user.id==interaction.guild.owner_id


async def _fetch_channel_snapshot(guild):
    """Fetch supported guild channels while tolerating Discord's newer types.

    discord.py 2.7.1 raises InvalidData for the whole response when Discord
    adds a guild-channel type it does not yet recognize. AIO only operates on
    text channels/categories, so re-fetch the raw response, construct the
    channel objects this library knows, and reserve unknown names against
    accidental duplicate creation.
    """
    try:
        return list(await guild.fetch_channels()), set()
    except discord.InvalidData as exc:
        if not re.fullmatch(r'Unknown channel type \d+ for channel ID \d+\.', str(exc)):
            raise

    raw_channels = await guild._state.http.get_all_guild_channels(guild.id)
    channels = []
    unknown_names = set()
    for data in raw_channels:
        factory, _ = _guild_channel_factory(data['type'])
        if factory is None:
            name = data.get('name')
            if name:
                unknown_names.add(str(name).casefold())
            log.warning('Skipping unsupported guild channel type %s (id %s) while preparing AIO.',
                        data.get('type'), data.get('id'))
            continue
        channels.append(factory(guild=guild, state=guild._state, data=data))
    return channels, unknown_names


async def plan(bot,guild):
    cfg=await load_config(bot.db,str(guild.id))
    if not manager_plus_roles(guild,cfg):raise ValueError('First configure at least one valid Manager role in /config roles.')
    if not guild.me:raise ValueError('Cannot verify the bot member.')
    channels, unknown_names = await _fetch_channel_snapshot(guild)
    by_id={str(c.id):c for c in channels}
    intents=await bot.db.fetchall('SELECT * FROM aio_channel_intents WHERE guild_id=?',(str(guild.id),))
    intents={x['config_key']:x for x in intents}
    items=[];outcomes={}
    native_sources={
        'health_manager_channel_id':('manager_health_channels','channel_id'),
        'staff_onboarding_panel_channel_id':('staff_onboarding_settings','panel_channel_id'),
        'staff_onboarding_audit_channel_id':('staff_onboarding_settings','audit_channel_id'),
        'application_panel_channel_id':('staff_app_settings','panel_channel_id'),
        'application_review_channel_id':('staff_app_settings','review_channel_id'),
        'application_accepted_channel_id':('staff_app_settings','accepted_channel_id'),
        'application_denied_channel_id':('staff_app_settings','denied_channel_id'),
        'strike_log_channel_id':('strike_settings','log_channel_id'),
        'private_strike_review_channel_id':('private_strike_settings','channel_id'),
    }
    for key,name,kind,parent,_ in SPECS:
        stored=cfg['channels'].get(key)
        if not stored and key in native_sources:
            table,column=native_sources[key]
            existing=await bot.db.fetchone(f'SELECT {column} FROM {table} WHERE guild_id=?',(str(guild.id),))
            stored=existing[column] if existing else None
        obj=by_id.get(str(stored)) if stored else None
        cls=discord.CategoryChannel if kind=='category' else discord.TextChannel
        if stored:
            state='reuse' if isinstance(obj,cls) else 'skip'
            why='configured ID exists; permissions unchanged' if state=='reuse' else 'configured ID is missing or wrong type; inspect it'
        elif key in intents:
            state='skip';why='previous create is recorded or unconfirmed; inspect and resolve it'
        elif name.casefold() in unknown_names or any(c.name.casefold()==name.casefold() and isinstance(c,cls) for c in channels):
            state='skip';why='same-name channel exists or has an unsupported type; inspect it before configuring'
        elif parent and outcomes[parent]=='skip':
            state='skip';why='parent category needs review'
        else:state='create';why='not configured or found'
        outcomes[key]=state
        items.append({'key':key,'name':name,'kind':kind,'parent':parent,'state':state,'why':why,'id':str(stored) if stored else None})
    return cfg,items,by_id


def fingerprint(cfg,items):
    return json.dumps({'items':items,'roles':cfg['roles']},sort_keys=True,separators=(',',':'))


def plan_text(items):
    lines=['**Create-only setup preview** — existing channels, messages, overwrites and positions will not be changed.','Discord does not support categories inside categories; public panels and private staff/log areas use separate categories.']
    for kind in ('create','reuse','skip'):
        group=[x for x in items if x['state']==kind]
        if group:lines.append('**'+kind.title()+':** '+', '.join(x['name']+(' ('+x['why']+')' if kind=='skip' else '') for x in group))
    lines.append('No channels will be moved or deleted. Existing access must be reviewed. Ticket panels are not reposted automatically.')
    lines.append('Confirmed destinations are linked for health alerts, basic onboarding, application panel/review/archive, and strike logs/private appeals. Role mappings, questions, and workflow activation still require review; AIO never opens submissions or enables onboarding automatically.')
    return '\n'.join(lines)


def overwrites(guild,cfg,kind):
    if kind=='public':
        return {guild.default_role:discord.PermissionOverwrite(view_channel=True,read_message_history=True,send_messages=False),guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,embed_links=True)}
    from cogs.tickets import sensitive_manager_roles
    roles=list(sensitive_manager_roles(guild,cfg) if kind=='private' else manager_plus_roles(guild,cfg))
    if kind=='support':
        for rid in cfg['roles']['staff_team_role_ids']+cfg['roles']['high_staff_role_ids']+cfg['roles']['ticket_manager_role_ids']:
            role=guild.get_role(int(rid)) if str(rid).isdigit() else None
            if role and role not in roles:roles.append(role)
    if not roles or any(role.id==guild.default_role.id for role in roles) or len(roles)>98:raise ValueError('Cannot build a safe private category: verify manager and staff roles.')
    result={guild.default_role:discord.PermissionOverwrite(view_channel=False),guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,manage_channels=True,read_message_history=True,embed_links=True,attach_files=True)}
    for role in roles:result[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
    return result


async def reserve(db,gid,item):
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            cfg=c.execute('SELECT data FROM configs WHERE guild_id=?',(gid,)).fetchone()
            raw=json.loads(cfg['data']) if cfg else {}
            if raw.get('channels',{}).get(item['key']) or c.execute('SELECT 1 FROM aio_channel_intents WHERE guild_id=? AND config_key=?',(gid,item['key'])).fetchone():c.rollback();return False
            c.execute("INSERT INTO aio_channel_intents(guild_id,config_key,channel_name,channel_type,state) VALUES(?,?,?,?,'creating')",(gid,item['key'],item['name'],item['kind']))
            c.commit();return True
        except Exception:c.rollback();raise


async def record_created(db,gid,key,channel_id):
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT data FROM configs WHERE guild_id=?',(gid,)).fetchone()
            raw=json.loads(row['data']) if row else {}
            channels=raw.setdefault('channels',{})
            if channels.get(key):
                c.execute("UPDATE aio_channel_intents SET state='conflict',channel_id=? WHERE guild_id=? AND config_key=?",(str(channel_id),gid,key));c.commit();return False
            channels[key]=str(channel_id)
            c.execute("INSERT INTO configs(guild_id,data,updated_at) VALUES(?,?,?) ON CONFLICT(guild_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",(gid,json.dumps(raw),now_iso()))
            c.execute("UPDATE aio_channel_intents SET state='done',channel_id=? WHERE guild_id=? AND config_key=?",(str(channel_id),gid,key))
            c.commit();return True
        except Exception:c.rollback();raise


async def aio_private_safe(guild, channel, cfg):
    if not isinstance(channel, discord.TextChannel) or getattr(getattr(channel, 'guild', None), 'id', None) != guild.id or not guild.me:
        return False
    if channel.permissions_for(guild.default_role).view_channel:
        return False
    from cogs.tickets import sensitive_manager_roles
    managers = {role.id for role in sensitive_manager_roles(guild, cfg)}
    if not managers:
        return False
    if not guild.chunked:
        try:
            await guild.chunk(cache=True)
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            return False
    if not guild.chunked:
        return False
    for role in guild.roles:
        if role.id in managers or role.id == guild.default_role.id or role.permissions.administrator:
            continue
        if channel.permissions_for(role).view_channel:
            return False
    for member in guild.members:
        if member.id in (guild.owner_id, guild.me.id) or member.guild_permissions.administrator:
            continue
        if any(role.id in managers for role in member.roles):
            continue
        if channel.permissions_for(member).view_channel:
            return False
    perms = channel.permissions_for(guild.me)
    return all(getattr(perms, name, False) for name in ('view_channel', 'send_messages', 'embed_links', 'read_message_history'))


async def configure_workflow_channel(bot, guild_id, key, channel_id):
    """Link a safely-created/reused AIO destination to its feature's native settings."""
    gid, cid = str(guild_id), str(channel_id)
    if key == 'health_manager_channel_id':
        old = await bot.db.fetchone('SELECT channel_id FROM manager_health_channels WHERE guild_id=?', (gid,))
        if old and old['channel_id'] and old['channel_id'] != cid:
            return False
        await bot.db.execute('INSERT INTO manager_health_channels(guild_id,channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id WHERE manager_health_channels.channel_id IS NULL OR manager_health_channels.channel_id=excluded.channel_id', (gid, cid))
    elif key in ('staff_onboarding_panel_channel_id', 'staff_onboarding_audit_channel_id'):
        col = 'panel_channel_id' if key.endswith('panel_channel_id') else 'audit_channel_id'
        old = await bot.db.fetchone(f'SELECT {col} FROM staff_onboarding_settings WHERE guild_id=?', (gid,))
        if old and old[col] and old[col] != cid:
            return False
        # New onboarding is enabled only after an operator configures trigger roles and notebook categories.
        await bot.db.execute(f"INSERT OR IGNORE INTO staff_onboarding_settings(guild_id,{col},panel_mode) VALUES(?,?,'shared')", (gid, cid))
        await bot.db.execute(f"UPDATE staff_onboarding_settings SET {col}=? WHERE guild_id=? AND ({col} IS NULL OR {col}=?)", (cid, gid, cid))
    elif key.startswith('application_'):
        from core import applications as apps
        field = {'application_panel_channel_id':'panel_channel_id', 'application_review_channel_id':'review_channel_id',
                 'application_accepted_channel_id':'accepted_channel_id', 'application_denied_channel_id':'denied_channel_id'}[key]
        settings = await apps.ensure_settings(bot.db, guild_id)
        if settings.get(field) and str(settings[field]) != cid:
            return False
        if not settings.get(field):
            await apps.set_settings(bot.db, guild_id, **{field: cid, **({'panel_message_id': None} if field == 'panel_channel_id' else {})})
    elif key == 'strike_log_channel_id':
        await bot.db.execute('INSERT OR IGNORE INTO strike_settings(guild_id,maximum) VALUES(?,3)', (gid,))
        old = await bot.db.fetchone('SELECT log_channel_id FROM strike_settings WHERE guild_id=?', (gid,))
        if old and old['log_channel_id'] and old['log_channel_id'] != cid:
            return False
        await bot.db.execute('UPDATE strike_settings SET log_channel_id=? WHERE guild_id=? AND (log_channel_id IS NULL OR log_channel_id=?)', (cid, gid, cid))
    elif key == 'private_strike_review_channel_id':
        await bot.db.execute('INSERT OR IGNORE INTO private_strike_settings(guild_id) VALUES(?)', (gid,))
        old = await bot.db.fetchone('SELECT channel_id FROM private_strike_settings WHERE guild_id=?', (gid,))
        if old and old['channel_id'] and old['channel_id'] != cid:
            return False
        await bot.db.execute('UPDATE private_strike_settings SET channel_id=? WHERE guild_id=? AND (channel_id IS NULL OR channel_id=?)', (cid, gid, cid))
    return True


async def execute(bot,interaction,cfg,items,by_id):
    guild=interaction.guild;gid=str(guild.id);created=[];skipped=[];available={}
    specmap={s[0]:s for s in SPECS}
    for x in items:
        if x['state']=='reuse':available[x['key']]=by_id[x['id']]
    for item in items:
        if item['state']!='create':
            if item['state']=='skip':skipped.append(item['name']+': '+item['why'])
            continue
        parent=available.get(item['parent']) if item['parent'] else None
        if item['parent'] and not parent:skipped.append(item['name']+': parent unavailable');continue
        # Refetch before every mutation to avoid creating an obvious duplicate.
        try:channels,unknown_names=await _fetch_channel_snapshot(guild)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,discord.InvalidData):skipped.append(item['name']+': could not verify current channels');break
        cls=discord.CategoryChannel if item['kind']=='category' else discord.TextChannel
        if item['name'].casefold() in unknown_names or any(c.name.casefold()==item['name'].casefold() and isinstance(c,cls) for c in channels):skipped.append(item['name']+': same-name channel exists or has an unsupported type; review');continue
        from types import SimpleNamespace
        try:fresh_actor=await guild.fetch_member(interaction.user.id)
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):skipped.append('Could not reverify the initiating member; remaining work stopped.');break
        check=SimpleNamespace(guild=guild,user=fresh_actor)
        if not await can_manage_exact_config(bot,check) or not actor_can_create(check):skipped.append('Initiator no longer has the required permissions; remaining work stopped.');break
        current=await load_config(bot.db,gid)
        if current['roles']!=cfg['roles']:skipped.append('Roles changed during setup; remaining work stopped.');break
        visibility=specmap[item['key']][4] if item['kind']=='category' else ('private' if item['parent']=='aio_log_category_id' else 'public')
        try:channel_overwrites=overwrites(guild,current,visibility)
        except ValueError as exc:skipped.append(item['name']+': '+str(exc));continue
        if not await reserve(bot.db,gid,item):skipped.append(item['name']+': configuration or create intent changed');continue
        try:
            if item['kind']=='category':
                channel=await guild.create_category(item['name'],overwrites=channel_overwrites,reason='Confirmed create-only bot setup')
            else:
                channel=await guild.create_text_channel(item['name'],category=parent,overwrites=channel_overwrites,reason='Confirmed create-only bot setup')
        except Exception:
            log.exception('AIO channel creation unconfirmed: %s',item['key'])
            await bot.db.execute("UPDATE aio_channel_intents SET state='uncertain' WHERE guild_id=? AND config_key=?",(gid,item['key']))
            skipped.append(item['name']+': creation unconfirmed; inspect Discord before resolving');continue
        try:saved=await record_created(bot.db,gid,item['key'],channel.id)
        except Exception:
            log.exception('AIO created channel but could not record it')
            skipped.append(item['name']+': created but saving unconfirmed; inspect before resolving');break
        if saved:created.append(item['name']);available[item['key']]=channel
        else:skipped.append(item['name']+': created but configuration changed; inspect the saved ID and created channel')
    private_feature_keys={'health_manager_channel_id','staff_onboarding_audit_channel_id','application_review_channel_id',
                          'application_accepted_channel_id','application_denied_channel_id','strike_log_channel_id','private_strike_review_channel_id'}
    for item in items:
        channel=available.get(item['key'])
        if not channel or item['key'] not in private_feature_keys:
            continue
        if item['state'] != 'create' and not await aio_private_safe(guild,channel,await load_config(bot.db,gid)):
            skipped.append(item['name']+': not linked to its feature because private Manager+ access could not be verified')
            continue
        try:
            linked=await configure_workflow_channel(bot,guild.id,item['key'],channel.id)
            if not linked:skipped.append(item['name']+': an existing feature destination was kept unchanged')
        except Exception:
            log.exception('Could not link AIO channel to feature settings: %s',item['key'])
            skipped.append(item['name']+': channel exists but native feature settings could not be saved')
    for item in items:
        channel=available.get(item['key'])
        if channel and item['key']=='staff_onboarding_panel_channel_id':
            try:
                if not await configure_workflow_channel(bot,guild.id,item['key'],channel.id):skipped.append(item['name']+': an existing feature destination was kept unchanged')
            except Exception:
                log.exception('Could not link onboarding panel channel')
                skipped.append(item['name']+': channel exists but native feature settings could not be saved')
        elif channel and item['key']=='application_panel_channel_id':
            try:
                if not await configure_workflow_channel(bot,guild.id,item['key'],channel.id):skipped.append(item['name']+': an existing feature destination was kept unchanged')
            except Exception:
                log.exception('Could not link applications panel channel')
                skipped.append(item['name']+': channel exists but native feature settings could not be saved')
    result='Create-only configuration update finished.\nCreated and configured: '+(', '.join(created) or 'none')+'\nReused: '+(', '.join(x['name'] for x in items if x['state']=='reuse') or 'none')+'\nExisting channels updated: none. Moved: none. Deleted: none.'
    if skipped:result+='\nSkipped/review: '+'; '.join(skipped)
    result+='\nReview channel access; administrators bypass restrictions. Existing panel messages were not reposted.'
    await interaction.followup.send(result[:1950],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class Confirm(SafeView):
    def __init__(self,bot,actor_id,fingerprint_value):
        super().__init__(timeout=300);self.bot,self.actor_id,self.fingerprint_value=bot,actor_id,fingerprint_value;self.lock=asyncio.Lock();self.used=False

    @ui.button(label='Create missing channels',style=discord.ButtonStyle.success)
    async def confirm(self,interaction,button):
        if interaction.user.id!=self.actor_id or not await can_manage_exact_config(self.bot,interaction) or not actor_can_create(interaction):return await interaction.response.send_message('Only the initiating authorised channel manager can confirm.',ephemeral=True)
        async with self.lock:
            if self.used:return await interaction.response.send_message('This confirmation has already been used.',ephemeral=True)
            self.used=True
            await interaction.response.defer(ephemeral=True,thinking=True)
            try:cfg,items,by_id=await plan(self.bot,interaction.guild)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError) as exc:return await interaction.followup.send('Cannot verify the setup plan: '+str(exc),ephemeral=True)
            if fingerprint(cfg,items)!=self.fingerprint_value:return await interaction.followup.send('The configuration or channels changed since the preview. Nothing was changed; open a new preview.',ephemeral=True)
            await execute(self.bot,interaction,cfg,items,by_id)

    @ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if interaction.user.id!=self.actor_id:return await interaction.response.send_message('Only the initiating manager can cancel.',ephemeral=True)
        async with self.lock:
            if self.used:return await interaction.response.send_message('This confirmation has already been used.',ephemeral=True)
            self.used=True;self.stop()
            await interaction.response.edit_message(content='Configuration update cancelled. No changes were made.',view=None)


async def open_update(bot,interaction):
    if not interaction.guild or not await can_manage_exact_config(bot,interaction) or not actor_can_create(interaction):return await interaction.response.send_message('An authorised configuration manager with Manage Channels must run this.',ephemeral=True)
    await interaction.response.defer(ephemeral=True,thinking=True)
    try:cfg,items,_=await plan(bot,interaction.guild)
    except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError) as exc:return await interaction.followup.send('Cannot prepare setup: '+str(exc),ephemeral=True)
    text=plan_text(items)
    if len(text)>1950:
        # Do not omit warning details from a plan someone is asked to approve.
        return await interaction.followup.send('The preview is too long to display safely. Resolve existing duplicate or unconfirmed channels in smaller steps before running setup.',ephemeral=True)
    await interaction.followup.send(text,view=Confirm(bot,interaction.user.id,fingerprint(cfg,items)),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    # The create-only channel plan is not the full feature readiness registry.
    # Show the currently integrated staff workflows alongside it without
    # conflating readiness with channel creation or blocking safe preview.
    dashboard=getattr(bot,'get_cog',lambda _name:None)('ConfigDashboard')
    if dashboard is not None:
        from cogs.setup_check import additional_feature_inventory
        try:lines=await additional_feature_inventory(dashboard,interaction.guild,cfg)
        except Exception:lines=['Could not verify workflow readiness; use /config check and the feature-specific readiness commands.']
        chunks=[];current='Additional staff workflow inventory (partial):\n'
        for line in lines:
            candidate=current+line+'\n'
            if len(candidate)>1800 and current.strip():chunks.append(current.rstrip());current=''
            current+=line+'\n'
        if current.strip():chunks.append(current.rstrip())
        if chunks:chunks[-1]+='\nFull ticket/giveaway/log checks are available in /config check; this preview creates channels only.'
        for chunk in chunks:
            await interaction.followup.send(chunk,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


async def resolve_intent(bot,interaction,key,channel,confirm_missing):
    """Explicit manager review; never deletes a channel or retries an API call."""
    guild=interaction.guild;gid=str(guild.id)
    if key not in {spec[0] for spec in SPECS} or bool(channel)==bool(confirm_missing):
        return 'Choose one valid setup item, and either provide its existing channel or confirm it is missing.'
    item=await bot.db.fetchone('SELECT * FROM aio_channel_intents WHERE guild_id=? AND config_key=?',(gid,key))
    if not item or item['state'] not in ('creating','uncertain','conflict'):
        return 'This setup item has no unconfirmed creation.'
    if item['state']=='creating':return 'Creation may still be running. Wait for it to finish; if interrupted, restart the bot before reviewing the operation.'
    channels,unknown_names=await _fetch_channel_snapshot(guild)
    cls=discord.CategoryChannel if item['channel_type']=='category' else discord.TextChannel
    matches=[c for c in channels if isinstance(c,cls) and c.name.casefold()==item['channel_name'].casefold()]
    unsupported_name_exists=item['channel_name'].casefold() in unknown_names
    if confirm_missing:
        if item['channel_id']:return 'A created channel ID is recorded. Inspect that channel; the reservation was not cleared.'
        if unsupported_name_exists:return 'A same-name channel has an unsupported type. Inspect it before clearing this reservation.'
        if matches:return 'A same-name channel exists. Inspect it and provide the channel instead.'
        # An explicit, informed confirmation is required; a renamed channel can
        # still exist. We never delete any Discord object.
        changed=await bot.db.execute_changed("DELETE FROM aio_channel_intents WHERE guild_id=? AND config_key=? AND state='uncertain' AND channel_id IS NULL",(gid,key))
        if not changed:return 'The reservation changed; inspect again.'
        return 'No same-name channel found. After your inspection, the reservation was cleared; a new preview may create one. Also check for renamed channels.'
    found=next((c for c in channels if c.id==channel.id),None)
    if not found or not isinstance(found,cls) or found.name.casefold()!=item['channel_name'].casefold():return 'The channel type or name does not match the reserved operation.'
    if item['channel_id'] and item['channel_id']!=str(found.id):return 'The supplied ID differs from the recorded created channel.'
    # Adopt no object based on a name alone. Supplying its ID is an explicit
    # manager decision; visibility still has to satisfy the private policy.
    spec=next(s for s in SPECS if s[0]==key)
    is_private=spec[4]=='private' or spec[3]=='aio_log_category_id'
    if is_private:
        from cogs.tickets import sensitive_manager,sensitive_manager_roles
        cfg=await load_config(bot.db,gid)
        if not guild.chunked:
            try:await guild.chunk(cache=True)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return 'Cannot verify complete server membership; nothing changed.'
        if not guild.chunked:return 'Cannot verify complete server membership; nothing changed.'
        managers={r.id for r in sensitive_manager_roles(guild,cfg)}
        if not managers or found.permissions_for(guild.default_role).view_channel:return 'The channel is not verified manager-only. Repair or choose a safe channel first.'
        for role in guild.roles:
            if role.id in managers or role.id==guild.default_role.id or role.permissions.administrator:continue
            if found.permissions_for(role).view_channel:return 'A non-manager role can view this channel. Nothing changed.'
        for member in guild.members:
            if member.id in (guild.owner_id,guild.me.id) or member.guild_permissions.administrator or sensitive_manager(member,cfg):continue
            if found.permissions_for(member).view_channel:return 'A non-manager member can view this channel. Nothing changed.'
    async with bot.db._lock:
        c=bot.db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            intent=c.execute('SELECT * FROM aio_channel_intents WHERE guild_id=? AND config_key=?',(gid,key)).fetchone()
            if not intent or intent['state'] not in ('uncertain','conflict'):
                c.rollback();return 'The reservation changed; inspect again.'
            old=c.execute('SELECT data FROM configs WHERE guild_id=?',(gid,)).fetchone();raw=json.loads(old['data']) if old else {}
            settings=raw.setdefault('channels',{});previous=settings.get(key)
            if previous and str(previous)!=str(found.id):c.rollback();return 'Configuration already points elsewhere; nothing was replaced.'
            settings[key]=str(found.id)
            c.execute('INSERT INTO configs(guild_id,data,updated_at) VALUES(?,?,?) ON CONFLICT(guild_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at',(gid,json.dumps(raw),now_iso()))
            c.execute("UPDATE aio_channel_intents SET state='done',channel_id=? WHERE guild_id=? AND config_key=?",(str(found.id),gid,key));c.commit()
        except Exception:c.rollback();raise
    return f'Channel {found.mention} recorded without changing its permissions or position.'
