"""Private ticket escalation and optional once-only winner-ticket DM reminders."""
import asyncio
import logging
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands
from core.config_store import load_config
from core.database import now_epoch
from cogs.private_strikes import safe_review_channel, is_manager
from cogs.tickets import can_manage_specific_ticket

log=logging.getLogger('bot.ticket_assistance')


def parse_created(value):
    try:
        return int(datetime.strptime(value,'%Y-%m-%d %H:%M:%S UTC').replace(tzinfo=timezone.utc).timestamp())
    except (TypeError,ValueError):
        return None


def escalation_marker(row):return f"Ticket escalation #{row['id']}"
def winner_marker(row):return f"Winner reminder #{row['id']}"


class TicketAssistance(commands.Cog):
    def __init__(self,bot):self.bot=bot;self.db=bot.db;self.task=None;self.locks={};self.cursors={}
    async def pending_page(self,gid,table,*,due=False):
        if table not in ('ticket_escalations','winner_claim_notices'):raise ValueError('Invalid outbox')
        key=(str(gid),table);cursor=self.cursors.get(key,0)
        clause=' AND due_at<=?' if due else ''
        async def page(start):
            params=(str(gid),start,now_epoch()) if due else (str(gid),start)
            return await self.db.fetchall(f"SELECT * FROM {table} WHERE guild_id=? AND state='pending' AND id>?{clause} ORDER BY id LIMIT 50",params)
        rows=await page(cursor)
        if not rows and cursor:
            self.cursors[key]=0;rows=await page(0)
        return key,rows
    async def cog_load(self):
        for table in ('ticket_escalations','winner_claim_notices'):
            await self.db.execute_changed(f"UPDATE {table} SET state='uncertain' WHERE state='sending'")
        self.task=asyncio.create_task(self.worker())
    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    for cfg in await self.db.fetchall('SELECT * FROM ticket_assistance_settings'):
                        await self.queue_winners(cfg)
                        await self.flush(cfg['guild_id'])
            except asyncio.CancelledError:raise
            except Exception:log.exception('Ticket assistance worker failed')
            await asyncio.sleep(30)
    async def queue_winners(self,settings):
        if not settings['winner_reminder_seconds'] or not settings['winner_enabled_at']:return
        rows=await self.db.fetchall("""SELECT t.* FROM tickets t JOIN winner_ticket_jobs j ON j.channel_id=t.channel_id AND j.winner_id=t.creator_id
            JOIN giveaways g ON g.id=j.giveaway_id AND g.guild_id=t.guild_id
            WHERE t.guild_id=? AND t.status='open' AND t.ticket_type='winner' AND t.is_test=0 AND t.reopened_manager_only=0 AND j.state='created'""",(settings['guild_id'],))
        for row in rows:
            created=parse_created(row['created_at'])
            if created is None:continue
            due=max(created,settings['winner_enabled_at'])+settings['winner_reminder_seconds']
            await self.db.execute_changed('INSERT OR IGNORE INTO winner_claim_notices(guild_id,ticket_id,winner_id,due_at) VALUES(?,?,?,?)',(row['guild_id'],row['id'],row['creator_id'],due))
    async def flush(self,guild_id):
        async with self.locks.setdefault(str(guild_id),asyncio.Lock()):
            guild=self.bot.get_guild(int(guild_id))
            if not guild:return
            settings=await self.db.fetchone('SELECT * FROM ticket_assistance_settings WHERE guild_id=?',(str(guild_id),))
            if not settings:return
            cfg=await load_config(self.db,str(guild_id))
            key,rows=await self.pending_page(guild_id,'ticket_escalations')
            for row in rows:
                self.cursors[key]=row['id']
                if not settings['escalation_channel_id'] or row['channel_id']!=settings['escalation_channel_id']:continue
                channel=guild.get_channel(int(row['channel_id']))
                if not await safe_review_channel(guild,channel,cfg):continue
                ticket=await self.db.fetchone('SELECT * FROM tickets WHERE guild_id=? AND id=?',(str(guild_id),row['ticket_id']))
                if not ticket:continue
                embed=discord.Embed(title='Private manager escalation',description=row['reason'],color=0xe67e22)
                embed.add_field(name='Ticket',value=f"#{ticket['id']} · <#{ticket['channel_id']}>",inline=False)
                embed.add_field(name='Requested by',value=f"<@{row['requester_id']}>",inline=False)
                embed.set_footer(text=escalation_marker(row))
                if not await self.db.execute_changed("UPDATE ticket_escalations SET state='sending' WHERE id=? AND state='pending'",(row['id'],)):continue
                try:
                    msg=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                    await self.db.execute_changed("UPDATE ticket_escalations SET state='sent',message_id=? WHERE id=? AND state='sending'",(str(msg.id),row['id']))
                except Exception:
                    await self.db.execute_changed("UPDATE ticket_escalations SET state='uncertain' WHERE id=? AND state='sending'",(row['id'],))
                    log.exception('Escalation %s delivery uncertain',row['id'])
            if not settings['winner_reminder_seconds']:
                await self.db.execute_changed("UPDATE winner_claim_notices SET state='cancelled' WHERE guild_id=? AND state='pending'",(str(guild_id),))
                return
            key,rows=await self.pending_page(guild_id,'winner_claim_notices',due=True)
            tickets=self.bot.get_cog('Tickets')
            if tickets is None:return
            for row in rows:
                self.cursors[key]=row['id']
                # Hold the ticket's regular close lock while checking and sending.
                ticket=await self.db.fetchone('SELECT * FROM tickets WHERE guild_id=? AND id=?',(str(guild_id),row['ticket_id']))
                if not ticket:continue
                async with tickets._close_locks.setdefault(int(ticket['channel_id']),asyncio.Lock()):
                    ticket=await self.db.fetchone("SELECT * FROM tickets WHERE guild_id=? AND id=? AND status='open' AND ticket_type='winner' AND is_test=0 AND reopened_manager_only=0",(str(guild_id),row['ticket_id']))
                    fresh=await self.db.fetchone('SELECT winner_reminder_seconds FROM ticket_assistance_settings WHERE guild_id=?',(str(guild_id),))
                    job=await self.db.fetchone("""SELECT 1 FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                        WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(ticket['channel_id'],row['winner_id'],str(guild_id))) if ticket else None
                    if not ticket or not fresh or not fresh['winner_reminder_seconds'] or not job:
                        await self.db.execute_changed("UPDATE winner_claim_notices SET state='cancelled' WHERE id=? AND state='pending'",(row['id'],));continue
                    # Fetch/create DM before claiming delivery: no send has happened yet.
                    try:
                        user=self.bot.get_user(int(row['winner_id'])) or await self.bot.fetch_user(int(row['winner_id']))
                        dm=await user.create_dm()
                    except discord.HTTPException:
                        continue
                    embed=discord.Embed(title='Winner ticket reminder',description=f"Your winner ticket in **{guild.name}** is still open: <#{ticket['channel_id']}>. Please check it if you still need to arrange your prize. This reminder does not change your prize or ticket.",color=0x5865f2)
                    embed.set_footer(text=winner_marker(row))
                    if not await self.db.execute_changed("UPDATE winner_claim_notices SET state='sending' WHERE id=? AND state='pending'",(row['id'],)):continue
                    try:
                        msg=await dm.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                        await self.db.execute_changed("UPDATE winner_claim_notices SET state='sent',message_id=? WHERE id=? AND state='sending'",(str(msg.id),row['id']))
                    except Exception:
                        await self.db.execute_changed("UPDATE winner_claim_notices SET state='uncertain' WHERE id=? AND state='sending'",(row['id'],))
                        log.exception('Winner reminder %s uncertain',row['id'])
    async def resolve(self,guild,kind,ident,confirm_missing):
        table={'escalation':'ticket_escalations','winner':'winner_claim_notices'}[kind]
        async with self.locks.setdefault(str(guild.id),asyncio.Lock()):
            row=await self.db.fetchone(f"SELECT * FROM {table} WHERE guild_id=? AND id=? AND state='uncertain'",(str(guild.id),ident))
            if not row:return 'No uncertain delivery with that ID.'
            if not confirm_missing:return 'Inspect the original destination and set confirm_missing:true only after verifying the message is absent.'
            try:
                if kind=='escalation':
                    channel=guild.get_channel(int(row['channel_id']))
                    cfg=await load_config(self.db,str(guild.id))
                    if not await safe_review_channel(guild,channel,cfg) or not channel.permissions_for(guild.me).read_message_history:
                        return 'Cannot verify private channel history; nothing was resent.'
                    target_marker=escalation_marker(row)
                else:
                    user=self.bot.get_user(int(row['winner_id'])) or await self.bot.fetch_user(int(row['winner_id']))
                    channel=await user.create_dm();target_marker=winner_marker(row)
                matches=[]
                async for msg in channel.history(limit=None):
                    if msg.author.id==self.bot.user.id and any(e.footer.text==target_marker for e in msg.embeds):
                        matches.append(msg)
                        if len(matches)>1:return 'Multiple matching messages found; inspect manually. Nothing was resent.'
                if matches:
                    await self.db.execute_changed(f"UPDATE {table} SET state='sent',message_id=? WHERE id=? AND state='uncertain'",(str(matches[0].id),row['id']))
                    return 'Existing delivery recovered; nothing was resent.'
                if kind=='escalation':
                    cfg=await self.db.fetchone('SELECT * FROM ticket_assistance_settings WHERE guild_id=?',(str(guild.id),))
                    if not cfg or not cfg['escalation_channel_id']:return 'Configure a private escalation channel first.'
                    await self.db.execute_changed("UPDATE ticket_escalations SET state='pending',channel_id=? WHERE id=? AND state='uncertain'",(cfg['escalation_channel_id'],row['id']))
                else:
                    await self.db.execute_changed("UPDATE winner_claim_notices SET state='pending' WHERE id=? AND state='uncertain'",(row['id'],))
                return 'Confirmed absent; queued for a checked retry.'
            except discord.HTTPException:
                return 'Could not verify destination history; nothing was resent.'


async def manager_check(interaction,db):
    return await is_manager(interaction,db)


class TicketAssistanceGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='ticket-assistance',description='Private escalations and winner reminders')
        self.bot,self.db=bot,bot.db
    @app_commands.command(name='config',description='Configure private escalations and winner reminders')
    @app_commands.describe(channel='Manager-only escalation channel',winner_hours='Hours until one DM; 0 disables',disable_escalations='Disable escalation requests')
    async def config(self,interaction:discord.Interaction,channel:discord.TextChannel=None,winner_hours:app_commands.Range[int,0,8760]=None,disable_escalations:bool=False):
        if not await manager_check(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure this.',ephemeral=True)
        if channel and disable_escalations:return await interaction.response.send_message('Choose a channel or disable escalations, not both.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        gid=str(interaction.guild.id)
        if channel and not await safe_review_channel(interaction.guild,channel,await load_config(self.db,gid)):
            return await interaction.followup.send('Cannot verify channel is manager-only. Check permissions and Server Members intent. Administrators bypass restrictions.',ephemeral=True)
        service=self.bot.get_cog('TicketAssistance')
        async with service.locks.setdefault(gid,asyncio.Lock()):
            await self.db.execute('INSERT OR IGNORE INTO ticket_assistance_settings(guild_id) VALUES(?)',(gid,))
            old=await self.db.fetchone('SELECT * FROM ticket_assistance_settings WHERE guild_id=?',(gid,))
            cid=None if disable_escalations else str(channel.id) if channel else old['escalation_channel_id']
            seconds=old['winner_reminder_seconds'] if winner_hours is None else winner_hours*3600
            enabled_at=(now_epoch() if seconds and not old['winner_reminder_seconds'] else old['winner_enabled_at']) if seconds else None
            await self.db.execute('UPDATE ticket_assistance_settings SET escalation_channel_id=?,winner_reminder_seconds=?,winner_enabled_at=? WHERE guild_id=?',(cid,seconds,enabled_at,gid))
            if cid and cid!=old['escalation_channel_id']:
                await self.db.execute_changed("UPDATE ticket_escalations SET channel_id=? WHERE guild_id=? AND state='pending'",(cid,gid))
            if winner_hours is not None:
                if not seconds:
                    await self.db.execute_changed("UPDATE winner_claim_notices SET state='cancelled' WHERE guild_id=? AND state='pending'",(gid,))
                else:
                    rows=await self.db.fetchall("SELECT n.id,t.created_at FROM winner_claim_notices n JOIN tickets t ON t.id=n.ticket_id WHERE n.guild_id=? AND n.state IN ('pending','cancelled') AND t.status='open'",(gid,))
                    for r in rows:
                        created=parse_created(r['created_at'])
                        if created is not None:
                            await self.db.execute_changed("UPDATE winner_claim_notices SET state='pending',due_at=? WHERE id=? AND state IN ('pending','cancelled')",(max(created,enabled_at)+seconds,r['id']))
        await interaction.followup.send(f"Escalation channel: {'<#'+cid+'>' if cid else 'off'} · Winner DM reminder: {seconds//3600} hours (0 = off). Only one reminder per ticket; enabling starts a fresh waiting period for already-open tickets. No prize is claimed or removed automatically. Administrators can view restricted channels.",ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='escalate',description='Privately ask managers to review this ticket')
    async def escalate(self,interaction:discord.Interaction,reason:str):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server members only.',ephemeral=True)
        cog=self.bot.get_cog('Tickets');ticket,guild,channel=await cog._ticket_or_error(interaction)
        if ticket is None:return
        cfg=await load_config(self.db,str(guild.id))
        if not can_manage_specific_ticket(interaction.user,cfg,ticket):return await interaction.response.send_message('You cannot manage or escalate this ticket.',ephemeral=True)
        if ticket['status']!='open':return await interaction.response.send_message('Only open tickets can be escalated.',ephemeral=True)
        if ticket['is_test']:return await interaction.response.send_message('Test tickets do not send real manager escalations.',ephemeral=True)
        reason=reason.strip()
        if not 1<=len(reason)<=1200:return await interaction.response.send_message('Enter a reason of 1–1200 characters.',ephemeral=True)
        settings=await self.db.fetchone('SELECT * FROM ticket_assistance_settings WHERE guild_id=?',(str(guild.id),))
        if not settings or not settings['escalation_channel_id']:return await interaction.response.send_message('Manager escalation is not configured.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        if not await safe_review_channel(guild,guild.get_channel(int(settings['escalation_channel_id'])),cfg):return await interaction.followup.send('The escalation channel is not verified private. Nothing was submitted.',ephemeral=True)
        ident=await self.db.execute('INSERT INTO ticket_escalations(guild_id,ticket_id,requester_id,reason,created_at,channel_id) VALUES(?,?,?,?,?,?)',(str(guild.id),ticket['id'],str(interaction.user.id),reason,now_epoch(),settings['escalation_channel_id']))
        await self.bot.get_cog('TicketAssistance').flush(guild.id)
        row=await self.db.fetchone('SELECT state FROM ticket_escalations WHERE id=?',(ident,))
        await interaction.followup.send(f"Escalation #{ident} saved. " + ('Delivered privately.' if row['state']=='sent' else 'Delivery is unconfirmed; ask a manager to check /ticket-assistance status. Do not submit again.'),ephemeral=True)
    @app_commands.command(name='status',description='Review unconfirmed escalation and reminder deliveries')
    async def status(self,interaction:discord.Interaction):
        if not await manager_check(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect deliveries.',ephemeral=True)
        gid=str(interaction.guild.id)
        es=await self.db.fetchall("SELECT id,state FROM ticket_escalations WHERE guild_id=? AND state IN ('pending','sending','uncertain') ORDER BY id LIMIT 20",(gid,))
        ws=await self.db.fetchall("SELECT id,state FROM winner_claim_notices WHERE guild_id=? AND state IN ('pending','sending','uncertain') ORDER BY id LIMIT 20",(gid,))
        text=lambda rows:', '.join(f"#{r['id']} {r['state']}" for r in rows) or 'none'
        await interaction.response.send_message(f'Escalations: {text(es)}\nWinner reminders: {text(ws)}\nUse /ticket-assistance resolve for uncertain deliveries.',ephemeral=True)
    @app_commands.command(name='info',description='Privately inspect an escalation or winner reminder')
    @app_commands.choices(kind=[app_commands.Choice(name='Escalation',value='escalation'),app_commands.Choice(name='Winner reminder',value='winner')])
    async def info(self,interaction:discord.Interaction,kind:app_commands.Choice[str],delivery_id:int):
        if not await manager_check(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect deliveries.',ephemeral=True)
        table={'escalation':'ticket_escalations','winner':'winner_claim_notices'}[kind.value]
        row=await self.db.fetchone(f'SELECT * FROM {table} WHERE guild_id=? AND id=?',(str(interaction.guild.id),delivery_id))
        if not row:return await interaction.response.send_message('Delivery not found.',ephemeral=True)
        if kind.value=='escalation':
            text=f"Escalation #{row['id']} · ticket #{row['ticket_id']} · requester {row['requester_id']} · {row['state']}\n\n{row['reason']}"
        else:
            text=f"Winner reminder #{row['id']} · ticket #{row['ticket_id']} · winner {row['winner_id']} · {row['state']} · due <t:{row['due_at']}:F>"
        await interaction.response.send_message(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='resolve',description='Recover an uncertain escalation or winner DM')
    @app_commands.choices(kind=[app_commands.Choice(name='Escalation',value='escalation'),app_commands.Choice(name='Winner reminder',value='winner')])
    async def resolve(self,interaction:discord.Interaction,kind:app_commands.Choice[str],delivery_id:int,confirm_missing:bool=False):
        if not await manager_check(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve deliveries.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('TicketAssistance').resolve(interaction.guild,kind.value,delivery_id,confirm_missing)
        await interaction.followup.send(result,ephemeral=True)
