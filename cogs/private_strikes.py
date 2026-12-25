"""Private strike appeals, manager notes and opt-in expiry reminders.

Delivery is persisted before a Discord send. A crash or ambiguous HTTP result is
never retried automatically. Every send revalidates effective channel privacy.
"""
from __future__ import annotations
import asyncio
import logging
import sqlite3
import discord
from discord import app_commands
from discord.ext import commands
from core.config_store import load_config
from core.database import now_epoch
from core.interaction_errors import SafeView,SafeModal
from core.management_checks import can_read_history, _without_everyone
from core.checks import manager_plus_roles, member_has_any_role
from cogs.tickets import sensitive_manager

log = logging.getLogger('bot.private_strikes')


async def safe_review_channel(guild, channel, cfg):
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id or guild.me is None:
        return False
    if channel.permissions_for(guild.default_role).view_channel:
        return False
    mine = channel.permissions_for(guild.me)
    if not all(getattr(mine,p,False) for p in ('view_channel','send_messages','embed_links')):
        return False
    if not guild.chunked:
        try:
            await guild.chunk(cache=True)
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            return False
    if not guild.chunked:
        return False
    cfg = _without_everyone(guild,cfg)
    roles = cfg['roles']
    lower = set(roles['staff_team_role_ids'] + roles['high_staff_role_ids']) - set(roles['manager_role_ids'])
    managers = {str(r.id) for r in manager_plus_roles(guild,cfg)} - lower
    for role in guild.roles:
        if role.id == guild.default_role.id or str(role.id) in managers or role.permissions.administrator:
            continue
        if channel.permissions_for(role).view_channel:
            return False
    for member in guild.members:
        if member.id in (guild.owner_id,guild.me.id) or member.guild_permissions.administrator:
            continue
        if member_has_any_role(member, managers):
            continue
        if channel.permissions_for(member).view_channel:
            return False
    return True


async def is_manager(interaction, db):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    return sensitive_manager(interaction.user, await load_config(db, str(interaction.guild.id)))


def marker(row):
    return f"Private strike delivery #{row['id']}"


async def can_review_panel(bot,interaction,gid,appeal_id,message_id):
    if not interaction.guild or str(interaction.guild.id)!=str(gid) or not await is_manager(interaction,bot.db):return False
    row=await bot.db.fetchone("SELECT * FROM private_strike_delivery WHERE guild_id=? AND kind='appeal' AND ref_id=? AND state='sent'",(str(gid),int(appeal_id)))
    if not row or row['message_id']!=str(message_id) or str(interaction.channel_id)!=row['channel_id']:return False
    channel=interaction.guild.get_channel(int(row['channel_id']))
    return await safe_review_channel(interaction.guild,channel,await load_config(bot.db,str(gid)))


class AppealDecisionModal(SafeModal):
    def __init__(self,bot,gid,appeal_id,message_id,decision):
        super().__init__(title='Accept appeal' if decision=='accepted' else 'Deny appeal')
        self.bot,self.gid,self.appeal_id,self.message_id,self.decision=bot,str(gid),int(appeal_id),str(message_id),decision
        self.note=discord.ui.TextInput(label='Decision note',style=discord.TextStyle.paragraph,max_length=1200,required=True)
        self.add_item(self.note)
    async def on_submit(self,i):
        if not await can_review_panel(self.bot,i,self.gid,self.appeal_id,self.message_id):return await i.response.send_message('Only authorised managers in the verified private review channel can decide this appeal.',ephemeral=True)
        note=self.note.value.strip()
        if not note:return await i.response.send_message('A decision note is required.',ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        service=self.bot.get_cog('PrivateStrikeService')
        result=await service.decide_appeal(self.gid,self.appeal_id,i.user.id,self.decision,note)
        if result=='decided':
            await service.flush_outcome_dm(self.gid)
            strikes=self.bot.get_cog('Strikes')
            if strikes:await strikes.flush(self.gid)
            state=await self.bot.db.fetchone('SELECT state FROM private_strike_outcome_dm WHERE appeal_id=?',(self.appeal_id,))
            await i.followup.send('Appeal '+self.decision+'. Outcome DM: '+(state['state'] if state else 'not recorded')+'.',ephemeral=True)
        else:await i.followup.send(result,ephemeral=True)


class AppealReviewView(SafeView):
    def __init__(self,bot,gid,appeal_id):
        super().__init__(timeout=None);self.bot,self.gid,self.appeal_id=bot,str(gid),int(appeal_id)
        for label,style,decision in [('Accept appeal',discord.ButtonStyle.success,'accepted'),('Deny appeal',discord.ButtonStyle.danger,'denied')]:
            button=discord.ui.Button(label=label,style=style,custom_id=f'private-strike-review:{self.gid}:{self.appeal_id}:{decision}')
            async def callback(i,action=decision):
                if not await can_review_panel(self.bot,i,self.gid,self.appeal_id,i.message.id):return await i.response.send_message('Only authorised managers in the verified private review channel can decide this appeal.',ephemeral=True)
                await i.response.send_modal(AppealDecisionModal(self.bot,self.gid,self.appeal_id,i.message.id,action))
            button.callback=callback;self.add_item(button)


class AppealFromDMModal(SafeModal):
    def __init__(self,guild_id,strike_id,user_id):
        super().__init__(title='Appeal strike')
        self.guild_id,self.strike_id,self.user_id=int(guild_id),int(strike_id),int(user_id)
        self.reason=discord.ui.TextInput(label='Why should this strike be reviewed?',style=discord.TextStyle.paragraph,min_length=1,max_length=1200)
        self.add_item(self.reason)
    async def on_submit(self,i):
        if i.guild is not None or i.user.id!=self.user_id:return await i.response.send_message('This appeal is only available to the person who received the strike.',ephemeral=True)
        await i.response.defer(thinking=True,ephemeral=True)
        service=i.client.get_cog('PrivateStrikeService')
        result=await service.submit_dm_appeal(self.guild_id,self.strike_id,self.user_id,self.reason.value)
        await i.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())


class AppealFromDMButton(discord.ui.DynamicItem[discord.ui.Button],template=r'strike-appeal:(?P<guild>\d+):(?P<strike>\d+):(?P<user>\d+)'):
    def __init__(self,guild_id,strike_id,user_id):
        self.guild_id,self.strike_id,self.user_id=int(guild_id),int(strike_id),int(user_id)
        super().__init__(discord.ui.Button(label='Appeal this strike',style=discord.ButtonStyle.primary,custom_id=f'strike-appeal:{self.guild_id}:{self.strike_id}:{self.user_id}'))
    @classmethod
    async def from_custom_id(cls,interaction,item,match):return cls(match['guild'],match['strike'],match['user'])
    async def callback(self,i):
        if i.guild is not None or i.user.id!=self.user_id:return await i.response.send_message('This appeal is only available to the person who received the strike.',ephemeral=True)
        await i.response.send_modal(AppealFromDMModal(self.guild_id,self.strike_id,self.user_id))


def strike_appeal_dm_view(guild_id,strike_id,user_id):
    view=discord.ui.View(timeout=None);view.add_item(AppealFromDMButton(guild_id,strike_id,user_id));return view


class PrivateStrikeService(commands.Cog):
    def __init__(self, bot):
        self.bot, self.db, self.task = bot, bot.db, None
        self.locks = {}

    async def cog_load(self):
        self.bot.add_dynamic_items(AppealFromDMButton)
        await self.db.execute_changed("UPDATE private_strike_delivery SET state='uncertain' WHERE state='sending'")
        await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='uncertain' WHERE state='sending'")
        rows=await self.db.fetchall("""SELECT d.guild_id,d.ref_id,d.message_id FROM private_strike_delivery d
            JOIN private_strike_appeals a ON a.id=d.ref_id AND a.guild_id=d.guild_id
            WHERE d.kind='appeal' AND d.state='sent' AND d.message_id IS NOT NULL AND a.status='pending'""")
        for row in rows:self.bot.add_view(AppealReviewView(self.bot,row['guild_id'],row['ref_id']),message_id=int(row['message_id']))
        self.task = asyncio.create_task(self.worker())

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot, 'runtime', None), 'emergency', False):
                    settings = await self.db.fetchall('SELECT * FROM private_strike_settings WHERE channel_id IS NOT NULL')
                    for setting in settings:
                        await self.queue_due(setting)
                        await self.flush(setting['guild_id'])
                    pending=await self.db.fetchall("SELECT DISTINCT guild_id FROM private_strike_outcome_dm WHERE state='pending'")
                    for item in pending:await self.flush_outcome_dm(item['guild_id'])
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Private strike worker failed')
            await asyncio.sleep(30)

    async def submit_dm_appeal(self,guild_id,strike_id,user_id,reason):
        gid,uid=str(guild_id),str(user_id);reason=reason.strip()
        if not 1<=len(reason)<=1200:return 'Enter a reason of 1–1200 characters.'
        guild=self.bot.get_guild(int(gid))
        if not guild:return 'The server is unavailable. Contact a manager privately.'
        member=guild.get_member(int(uid))
        if member is None:
            try:member=await guild.fetch_member(int(uid))
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return 'Your server membership could not be verified. Contact a manager privately.'
        if not member:return 'Your server membership could not be verified. Contact a manager privately.'
        settings=await self.db.fetchone('SELECT * FROM private_strike_settings WHERE guild_id=?',(gid,))
        if not settings or not settings['channel_id']:return 'Private review is not configured. Contact a manager privately.'
        if not await safe_review_channel(guild,guild.get_channel(int(settings['channel_id'])),await load_config(self.db,gid)):
            return 'The review channel cannot currently be verified as private. No appeal was submitted; contact a manager privately.'
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                strike=c.execute('SELECT id FROM staff_strikes WHERE guild_id=? AND id=? AND user_id=?',(gid,int(strike_id),uid)).fetchone()
                if not strike:c.rollback();return 'No strike with that ID belongs to you in this server.'
                appeal=c.execute('INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at) VALUES(?,?,?,?,?)',(gid,int(strike_id),uid,reason,now_epoch())).lastrowid
                delivery=c.execute("INSERT INTO private_strike_delivery(guild_id,kind,ref_id,strike_id,user_id,channel_id,created_at) VALUES(?,'appeal',?,?,?,?,?)",(gid,appeal,int(strike_id),uid,settings['channel_id'],now_epoch())).lastrowid
                c.commit()
            except sqlite3.IntegrityError:
                c.rollback();return 'You already have a pending appeal for this strike.'
            except Exception:c.rollback();raise
        await self.flush(gid)
        row=await self.db.fetchone('SELECT state FROM private_strike_delivery WHERE id=?',(delivery,))
        detail='Delivered privately.' if row['state']=='sent' else 'Delivery is not confirmed; ask a manager to check. Do not submit again.'
        return f'Appeal #{appeal} saved. {detail} The strike has not been removed.'

    async def decide_appeal(self,guild_id,appeal_id,actor_id,decision,note):
        """Commit one decision and its canonical strike removal in one transaction."""
        from cogs.strikes import remove_in_transaction
        if decision not in ('accepted','denied') or not isinstance(note,str) or not 1<=len(note.strip())<=1200:return 'A valid decision and note are required.'
        note=note.strip();gid=str(guild_id)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute("SELECT * FROM private_strike_appeals WHERE guild_id=? AND id=? AND status='pending'",(gid,int(appeal_id))).fetchone()
                if not row:c.rollback();return 'This appeal is no longer pending.'
                if decision=='accepted':
                    result=remove_in_transaction(c,gid,row['user_id'],row['strike_id'],actor_id,f'Appeal #{appeal_id} accepted')
                    if result is None:c.rollback();return 'The associated strike is no longer active. Review its history before deciding.'
                c.execute("UPDATE private_strike_appeals SET status=?,reviewer_id=?,review_note=?,reviewed_at=? WHERE guild_id=? AND id=? AND status='pending'",(decision,str(actor_id),note,now_epoch(),gid,int(appeal_id)))
                c.execute("INSERT INTO private_strike_outcome_dm(appeal_id,guild_id,user_id) VALUES(?,?,?)",(int(appeal_id),gid,row['user_id']))
                c.commit();return 'decided'
            except Exception:c.rollback();raise

    async def flush_outcome_dm(self,guild_id):
        """Claim outcome notices before DM; never blindly retry an uncertain send."""
        gid=str(guild_id)
        rows=await self.db.fetchall("SELECT d.*,a.status,a.strike_id,a.review_note FROM private_strike_outcome_dm d JOIN private_strike_appeals a ON a.id=d.appeal_id WHERE d.guild_id=? AND d.state='pending' ORDER BY d.appeal_id LIMIT 50",(gid,))
        for row in rows:
            try:user=await self.bot.fetch_user(int(row['user_id']))
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):continue
            claimed=await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='sending' WHERE appeal_id=? AND state='pending'",(row['appeal_id'],))
            if not claimed:continue
            embed=discord.Embed(title='Strike appeal '+row['status'],description=f"Appeal #{row['appeal_id']} · Strike #{row['strike_id']}\n\n{row['review_note']}",color=0x5865f2)
            try:
                message=await user.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='sent',message_id=? WHERE appeal_id=? AND state='sending'",(str(message.id),row['appeal_id']))
            except discord.Forbidden:
                await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='failed' WHERE appeal_id=? AND state='sending'",(row['appeal_id'],))
            except Exception:
                await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='uncertain' WHERE appeal_id=? AND state='sending'",(row['appeal_id'],))
                log.warning('Appeal outcome DM %s could not be confirmed',row['appeal_id'])

    async def list_outcome_dms(self,guild_id,page=1):
        gid=str(guild_id);page=max(1,int(page))
        return await self.db.fetchall("SELECT d.appeal_id,d.user_id,d.state,d.message_id,a.status,a.strike_id FROM private_strike_outcome_dm d JOIN private_strike_appeals a ON a.id=d.appeal_id WHERE d.guild_id=? ORDER BY CASE d.state WHEN 'uncertain' THEN 0 WHEN 'failed' THEN 1 WHEN 'pending' THEN 2 WHEN 'sending' THEN 3 ELSE 4 END,d.appeal_id DESC LIMIT 10 OFFSET ?",(gid,(page-1)*10))

    async def resolve_outcome_dm(self,guild_id,appeal_id,action):
        """Reconcile an outcome DM without blindly resending ambiguous messages.

        - failed -> pending: only when a manager explicitly confirms DMs may now
          work (the previous failure was a known Forbidden, not an ambiguous send).
        - uncertain -> resolved: only when a manager explicitly confirms they have
          handled the outcome manually. Never resend uncertain DMs.
        """
        gid=str(guild_id);action=str(action)
        row=await self.db.fetchone('SELECT * FROM private_strike_outcome_dm WHERE guild_id=? AND appeal_id=?',(gid,int(appeal_id)))
        if not row:return 'Outcome DM record not found.'
        state=row['state']
        if action=='retry_failed':
            if state!='failed':return f'Only failed outcome DMs can be re-queued (current state: {state}). Uncertain outcomes must not be resent automatically.'
            changed=await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='pending',message_id=NULL WHERE guild_id=? AND appeal_id=? AND state='failed'",(gid,int(appeal_id)))
            return 'Outcome DM re-queued for delivery.' if changed else 'Outcome DM could not be updated.'
        if action=='mark_resolved':
            if state not in ('uncertain','failed'):return f'Only uncertain or failed outcome DMs can be marked resolved (current state: {state}).'
            changed=await self.db.execute_changed("UPDATE private_strike_outcome_dm SET state='resolved' WHERE guild_id=? AND appeal_id=? AND state=?",(gid,int(appeal_id),state))
            return 'Outcome DM marked as resolved. No message was sent.' if changed else 'Outcome DM could not be updated.'
        return 'Unknown action.'

    async def queue_due(self, settings):
        lead = settings['reminder_seconds']
        if not lead or not settings['channel_id']:
            return
        now = now_epoch()
        # Expiry notices are only useful while automatic expiry is enabled.
        await self.db.execute_changed("""INSERT OR IGNORE INTO private_strike_delivery
            (guild_id,kind,ref_id,strike_id,user_id,channel_id,created_at)
            SELECT s.guild_id,'expiry',s.id,s.id,s.user_id,?,? FROM staff_strikes s
            JOIN strike_settings cfg ON cfg.guild_id=s.guild_id AND cfg.auto_expiry=1
            WHERE s.guild_id=? AND s.state='active' AND s.expires_at>? AND s.expires_at<=?""",
            (settings['channel_id'],now,settings['guild_id'],now,now+lead))
        # Cancelled means no send was attempted; re-enable it if an active
        # strike is still in the configured reminder window. Never reset sent
        # or uncertain deliveries.
        await self.db.execute_changed("""UPDATE private_strike_delivery SET state='pending',channel_id=?
            WHERE guild_id=? AND kind='expiry' AND state='cancelled' AND strike_id IN
            (SELECT s.id FROM staff_strikes s JOIN strike_settings cfg ON cfg.guild_id=s.guild_id AND cfg.auto_expiry=1
             WHERE s.guild_id=? AND s.state='active' AND s.expires_at>? AND s.expires_at<=?)""",
            (settings['channel_id'],settings['guild_id'],settings['guild_id'],now,now+lead))

    async def flush(self, guild_id):
        async with self.locks.setdefault(str(guild_id), asyncio.Lock()):
            guild = self.bot.get_guild(int(guild_id))
            if not guild:
                return
            rows = await self.db.fetchall("SELECT * FROM private_strike_delivery WHERE guild_id=? AND state='pending' ORDER BY id LIMIT 50", (str(guild_id),))
            for row in rows:
                if getattr(getattr(self.bot, 'runtime', None), 'emergency', False):
                    break
                setting = await self.db.fetchone('SELECT * FROM private_strike_settings WHERE guild_id=?', (str(guild_id),))
                if not setting or not setting['channel_id'] or str(row['channel_id']) != setting['channel_id']:
                    continue
                strike = await self.db.fetchone('SELECT * FROM staff_strikes WHERE guild_id=? AND id=?', (str(guild_id),row['strike_id']))
                if not strike:
                    await self.db.execute_changed("UPDATE private_strike_delivery SET state='cancelled' WHERE id=? AND state='pending'", (row['id'],))
                    continue
                if row['kind'] == 'expiry':
                    active = await self.db.fetchone('SELECT auto_expiry FROM strike_settings WHERE guild_id=?',(str(guild_id),))
                    if not setting['reminder_seconds'] or not active or not active['auto_expiry'] or strike['state'] != 'active' or not strike['expires_at'] or strike['expires_at'] <= now_epoch():
                        await self.db.execute_changed("UPDATE private_strike_delivery SET state='cancelled' WHERE id=? AND state='pending'", (row['id'],))
                        continue
                channel = guild.get_channel(int(row['channel_id']))
                cfg = await load_config(self.db, str(guild_id))
                if not await safe_review_channel(guild, channel, cfg):
                    continue
                if row['kind'] == 'appeal':
                    appeal = await self.db.fetchone('SELECT * FROM private_strike_appeals WHERE guild_id=? AND id=?',(str(guild_id),row['ref_id']))
                    if not appeal or appeal['status'] != 'pending':
                        await self.db.execute_changed("UPDATE private_strike_delivery SET state='cancelled' WHERE id=? AND state='pending'", (row['id'],))
                        continue
                    embed = discord.Embed(title='Private strike appeal', description=f"Strike #{row['strike_id']} · Staff member <@{row['user_id']}>\n\n{appeal['reason']}",color=0x5865f2)
                    embed.add_field(name='Appeal ID',value=str(appeal['id']))
                else:
                    embed = discord.Embed(title='Strike expiry reminder',description=f"Strike #{strike['id']} for <@{strike['user_id']}> is due to expire <t:{strike['expires_at']}:R>. No strike reason is included.",color=0xe67e22)
                embed.set_footer(text=marker(row))
                claimed = await self.db.execute_changed("UPDATE private_strike_delivery SET state='sending' WHERE id=? AND state='pending'", (row['id'],))
                if not claimed:
                    continue
                try:
                    view=AppealReviewView(self.bot,guild_id,row['ref_id']) if row['kind']=='appeal' else None
                    message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                    await self.db.execute_changed("UPDATE private_strike_delivery SET state='sent',message_id=? WHERE id=? AND state='sending'", (str(message.id),row['id']))
                    if view:self.bot.add_view(view,message_id=message.id)
                except Exception:
                    await self.db.execute_changed("UPDATE private_strike_delivery SET state='uncertain' WHERE id=? AND state='sending'", (row['id'],))
                    log.exception('Private strike delivery %s uncertain',row['id'])

    async def resolve(self, guild, delivery_id, confirm_missing):
        async with self.locks.setdefault(str(guild.id), asyncio.Lock()):
            row = await self.db.fetchone("SELECT * FROM private_strike_delivery WHERE guild_id=? AND id=? AND state='uncertain'", (str(guild.id),delivery_id))
            if not row:
                return 'No uncertain delivery with that ID.'
            if not confirm_missing:
                return 'Inspect the review channel, then use confirm_missing:true only if the message is absent.'
            channel = guild.get_channel(int(row['channel_id']))
            cfg = await load_config(self.db,str(guild.id))
            if not await safe_review_channel(guild,channel,cfg) or not can_read_history(guild,channel):
                return 'Cannot verify private channel and full message history. Restore access first; nothing was resent.'
            try:
                found=[]
                async for message in channel.history(limit=None):
                    if message.author.id == self.bot.user.id and any(e.footer.text == marker(row) for e in message.embeds):
                        found.append(message)
                        if len(found)>1:
                            return 'Multiple matching messages found; inspect manually. Nothing was resent.'
            except discord.HTTPException:
                return 'Could not inspect channel history. Nothing was resent.'
            if found:
                await self.db.execute_changed("UPDATE private_strike_delivery SET state='sent',message_id=? WHERE id=? AND state='uncertain'",(str(found[0].id),row['id']))
                return 'Existing message recovered; nothing was resent.'
            setting=await self.db.fetchone('SELECT * FROM private_strike_settings WHERE guild_id=?',(str(guild.id),))
            if not setting or not setting['channel_id']:
                return 'Set a private review channel before retrying.'
            await self.db.execute_changed("UPDATE private_strike_delivery SET state='pending',channel_id=? WHERE id=? AND state='uncertain'",(setting['channel_id'],row['id']))
            return 'Confirmed absent; queued for a privacy-checked retry.'


class PrivateStrikeGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='private-strikes',description='Private strike appeals and manager follow-up')
        self.bot, self.db = bot, bot.db

    @app_commands.command(name='config',description='Configure private strike review channel and reminders')
    @app_commands.describe(channel='Manager-only review channel',reminder_hours='Hours before expiry; 0 disables reminders',disable_channel='Disable private delivery')
    async def config(self, interaction: discord.Interaction, channel: discord.TextChannel = None, reminder_hours: app_commands.Range[int,0,8760] = None, disable_channel: bool = False):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ and administrators can configure private strike reviews.',ephemeral=True)
        if channel and disable_channel:
            return await interaction.response.send_message('Choose a channel or disable it, not both.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        gid=str(interaction.guild.id)
        if channel:
            cfg=await load_config(self.db,gid)
            if not await safe_review_channel(interaction.guild,channel,cfg):
                return await interaction.followup.send('Channel is not verifiably Manager-only, or the bot lacks access. Check roles, individual overrides and Server Members intent. Administrators can always see channels.',ephemeral=True)
        await self.db.execute('INSERT OR IGNORE INTO private_strike_settings(guild_id) VALUES(?)',(gid,))
        old=await self.db.fetchone('SELECT * FROM private_strike_settings WHERE guild_id=?',(gid,))
        cid=None if disable_channel else str(channel.id) if channel else old['channel_id']
        seconds=old['reminder_seconds'] if reminder_hours is None else reminder_hours*3600
        await self.db.execute('UPDATE private_strike_settings SET channel_id=?,reminder_seconds=? WHERE guild_id=?',(cid,seconds,gid))
        if cid and cid != old['channel_id']:
            await self.db.execute_changed("UPDATE private_strike_delivery SET channel_id=? WHERE guild_id=? AND state='pending'",(cid,gid))
        pending=await self.db.fetchall("SELECT id,state FROM private_strike_delivery WHERE guild_id=? AND state IN ('pending','uncertain','sending') ORDER BY id LIMIT 20",(gid,))
        status=', '.join(f"#{r['id']} {r['state']}" for r in pending) or 'none'
        await interaction.followup.send(f"Review channel: {'<#'+cid+'>' if cid else 'off'} · Expiry reminders: {seconds//3600} hours before expiry (0 = off). Unconfirmed delivery IDs: {status}. Use /private-strikes resolve for uncertain deliveries. Administrators can always view channels.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='queue',description='Privately list pending strike appeals (Manager+)')
    async def queue(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ can inspect pending appeals.',ephemeral=True)
        rows=await self.db.fetchall("""SELECT id,strike_id,user_id,created_at FROM private_strike_appeals
            WHERE guild_id=? AND status='pending' ORDER BY created_at,id LIMIT 21""",(str(interaction.guild.id),))
        lines=[]
        for row in rows[:20]:
            uid=str(row['user_id'] or '')
            user=uid if uid.isascii() and uid.isdigit() and 1<=len(uid)<=24 else 'unknown'
            created=f"<t:{int(row['created_at'])}:R>" if row['created_at'] else 'unknown'
            lines.append(f"**Appeal #{row['id']}** · Strike #{row['strike_id']} · staff member `{user}` · submitted {created}")
        description='\n'.join(lines) or 'There are no pending strike appeals in this server.'
        embed=discord.Embed(title='Pending strike appeals',description=description,color=0x5865f2)
        note='Use `/private-strikes appeal-info` before deciding; appeal reasons are not included here.'
        if len(rows)>20:note='Showing the 20 oldest pending appeals. '+note
        embed.set_footer(text=note)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='appeal',description='Privately request review of your own strike')
    async def appeal(self, interaction: discord.Interaction, strike_id: int, reason: str):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('Server members only.',ephemeral=True)
        reason=reason.strip()
        if not 1<=len(reason)<=1200:
            return await interaction.response.send_message('Enter a reason of 1–1200 characters.',ephemeral=True)
        gid,uid=str(interaction.guild.id),str(interaction.user.id)
        strike=await self.db.fetchone('SELECT id FROM staff_strikes WHERE guild_id=? AND id=? AND user_id=?',(gid,strike_id,uid))
        settings=await self.db.fetchone('SELECT * FROM private_strike_settings WHERE guild_id=?',(gid,))
        if not strike:
            return await interaction.response.send_message('No strike with that ID belongs to you in this server.',ephemeral=True)
        if not settings or not settings['channel_id']:
            return await interaction.response.send_message('Private review is not configured. Contact a manager privately.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        if not await safe_review_channel(interaction.guild,interaction.guild.get_channel(int(settings['channel_id'])),await load_config(self.db,gid)):
            return await interaction.followup.send('The manager review channel is not currently verified as private. Contact a manager privately; no appeal was submitted.',ephemeral=True)
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                appeal=c.execute('INSERT INTO private_strike_appeals(guild_id,strike_id,user_id,reason,created_at) VALUES(?,?,?,?,?)',(gid,strike_id,uid,reason,now_epoch())).lastrowid
                delivery=c.execute("INSERT INTO private_strike_delivery(guild_id,kind,ref_id,strike_id,user_id,channel_id,created_at) VALUES(?,'appeal',?,?,?,?,?)",(gid,appeal,strike_id,uid,settings['channel_id'],now_epoch())).lastrowid
                c.commit()
            except sqlite3.IntegrityError:
                c.rollback()
                return await interaction.followup.send('You already have a pending appeal for this strike.',ephemeral=True)
            except Exception:
                c.rollback();raise
        await self.bot.get_cog('PrivateStrikeService').flush(gid)
        row=await self.db.fetchone('SELECT state FROM private_strike_delivery WHERE id=?',(delivery,))
        detail='Delivered privately.' if row['state']=='sent' else 'Delivery is not confirmed; a manager can check /private-strikes config. Do not submit again.'
        await interaction.followup.send(f'Appeal #{appeal} saved. {detail} The strike has not been removed.',ephemeral=True)

    @app_commands.command(name='note',description='Add a dated manager-only follow-up note')
    async def note(self, interaction: discord.Interaction, strike_id: int, note: str):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ can add private follow-up notes.',ephemeral=True)
        note=note.strip();gid=str(interaction.guild.id)
        if not 1<=len(note)<=1200:
            return await interaction.response.send_message('Enter a note of 1–1200 characters.',ephemeral=True)
        if not await self.db.fetchone('SELECT id FROM staff_strikes WHERE guild_id=? AND id=?',(gid,strike_id)):
            return await interaction.response.send_message('Strike not found.',ephemeral=True)
        ident=await self.db.execute('INSERT INTO private_strike_notes(guild_id,strike_id,actor_id,note,created_at) VALUES(?,?,?,?,?)',(gid,strike_id,str(interaction.user.id),note,now_epoch()))
        await interaction.response.send_message(f'Private note #{ident} added. Original strike and removal history are unchanged.',ephemeral=True)

    @app_commands.command(name='notes',description='View dated manager-only strike notes')
    async def notes(self, interaction: discord.Interaction, strike_id: int, page: app_commands.Range[int,1]=1):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ can view private follow-up notes.',ephemeral=True)
        rows=await self.db.fetchall('SELECT * FROM private_strike_notes WHERE guild_id=? AND strike_id=? ORDER BY id DESC LIMIT 3 OFFSET ?',(str(interaction.guild.id),strike_id,(page-1)*3))
        embed=discord.Embed(title=f'Private notes · Strike #{strike_id}',description=f'Page {page}',color=0x5865f2)
        for r in rows:
            embed.add_field(name=f"Note #{r['id']} · <t:{r['created_at']}:F> · by {r['actor_id']}",value=r['note'],inline=False)
        if not rows:embed.description+='\nNo notes on this page.'
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='review',description='Deprecated: use decide to accept or deny an appeal')
    async def review(self, interaction: discord.Interaction, appeal_id: int, note: str):
        if not await is_manager(interaction,self.db):
            return await interaction.response.send_message('Only Manager+ can review appeals.',ephemeral=True)
        await interaction.response.send_message('This action no longer changes appeal status. Use /private-strikes decide, choose Accepted or Denied, and provide a decision note.',ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='decide',description='Accept or deny a pending strike appeal')
    @app_commands.choices(decision=[app_commands.Choice(name='Accept and remove strike',value='accepted'),app_commands.Choice(name='Deny and keep strike',value='denied')])
    async def decide(self,interaction:discord.Interaction,appeal_id:int,decision:app_commands.Choice[str],note:str):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can decide appeals.',ephemeral=True)
        settings=await self.db.fetchone('SELECT * FROM private_strike_settings WHERE guild_id=?',(str(interaction.guild.id),))
        channel=interaction.guild.get_channel(int(settings['channel_id'])) if settings and settings['channel_id'] else None
        if not await safe_review_channel(interaction.guild,channel,await load_config(self.db,str(interaction.guild.id))):return await interaction.response.send_message('The private review channel cannot be verified.',ephemeral=True)
        if not 1<=len(note.strip())<=1200:return await interaction.response.send_message('A decision note of 1–1200 characters is required.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        service=self.bot.get_cog('PrivateStrikeService')
        result=await service.decide_appeal(interaction.guild.id,appeal_id,interaction.user.id,decision.value,note)
        if result=='decided':
            await service.flush_outcome_dm(interaction.guild.id)
            strikes=self.bot.get_cog('Strikes')
            if strikes:await strikes.flush(interaction.guild.id)
            dm=await self.db.fetchone('SELECT state FROM private_strike_outcome_dm WHERE appeal_id=?',(appeal_id,))
            result=f'Appeal {decision.value}. Outcome DM: {dm["state"] if dm else "not recorded"}.'
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='appeal-info',description='Privately inspect an appeal and any review decision')
    async def appeal_info(self, interaction: discord.Interaction, appeal_id: int):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect appeals.',ephemeral=True)
        row=await self.db.fetchone('SELECT * FROM private_strike_appeals WHERE guild_id=? AND id=?',(str(interaction.guild.id),appeal_id))
        if not row:return await interaction.response.send_message('Appeal not found.',ephemeral=True)
        embed=discord.Embed(title=f"Appeal #{row['id']} · Strike #{row['strike_id']}",description=row['reason'],color=0x5865f2)
        embed.add_field(name='Submitted',value=f"<t:{row['created_at']}:F> · User {row['user_id']}",inline=False)
        embed.add_field(name='Review',value=(f"<t:{row['reviewed_at']}:F> · Manager {row['reviewer_id']}\n{row['review_note']}" if row['reviewed_at'] else 'Pending'),inline=False)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='delivery',description='Privately inspect an unconfirmed delivery')
    async def delivery(self, interaction: discord.Interaction, delivery_id: int):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect deliveries.',ephemeral=True)
        row=await self.db.fetchone('SELECT * FROM private_strike_delivery WHERE guild_id=? AND id=?',(str(interaction.guild.id),delivery_id))
        if not row:return await interaction.response.send_message('Delivery not found.',ephemeral=True)
        ref=f"Appeal #{row['ref_id']}" if row['kind']=='appeal' else f"Expiry reminder for strike #{row['strike_id']}"
        await interaction.response.send_message(f"Delivery #{row['id']}: {row['state']} · {ref} · staff member {row['user_id']} · destination <#{row['channel_id']}>. Use /private-strikes appeal-info for appeal details and /private-strikes resolve if uncertain.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve',description='Recover or retry an uncertain private delivery')
    async def resolve(self, interaction: discord.Interaction, delivery_id: int, confirm_missing: bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve deliveries.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('PrivateStrikeService').resolve(interaction.guild,delivery_id,confirm_missing)
        await interaction.followup.send(result,ephemeral=True)

    @app_commands.command(name='outcome-dms',description='List appeal outcome DM delivery states')
    async def outcome_dms(self, interaction: discord.Interaction, page: app_commands.Range[int,1]=1):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect outcome DMs.',ephemeral=True)
        rows=await self.bot.get_cog('PrivateStrikeService').list_outcome_dms(interaction.guild.id,page)
        embed=discord.Embed(title='Appeal outcome DMs',description=f'Page {page}. Uncertain DMs are never resent automatically.',color=0x5865f2)
        for row in rows:
            embed.add_field(name=f"Appeal #{row['appeal_id']} · Strike #{row['strike_id']} · {row['status']}",value=f"User {row['user_id']} · state: {row['state']}" + (f" · message {row['message_id']}" if row['message_id'] else ''),inline=False)
        if not rows:embed.description=(embed.description or '')+'\nNo outcome DM records on this page.'
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-outcome-dm',description='Reconcile an appeal outcome DM (no blind resend for uncertain)')
    @app_commands.choices(action=[app_commands.Choice(name='Re-queue failed DM (Forbidden/DMS closed before)',value='retry_failed'),app_commands.Choice(name='Mark uncertain/failed as manually resolved',value='mark_resolved')])
    async def resolve_outcome_dm(self, interaction: discord.Interaction, appeal_id: int, action: app_commands.Choice[str], confirm: bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve outcome DMs.',ephemeral=True)
        if not confirm:return await interaction.response.send_message('Set confirm:true only after reviewing the outcome. Uncertain DMs are never resent automatically; use mark_resolved when you have handled it manually.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        service=self.bot.get_cog('PrivateStrikeService')
        result=await service.resolve_outcome_dm(interaction.guild.id,appeal_id,action.value)
        if action.value=='retry_failed' and 're-queued' in result.lower():await service.flush_outcome_dm(interaction.guild.id)
        await interaction.followup.send(result,ephemeral=True)
