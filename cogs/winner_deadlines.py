"""Manager-started winner deadlines; no timer starts on unconfirmed delivery.

One bot process is required: ticket closure and warning delivery share its
per-channel lock. External reward systems cannot be enforced here.
"""
import asyncio
import logging
import math
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands
from core.database import now_epoch
from core.category_refresh import snapshot, dump
from core.category_winner_privacy import winner_changes_safe
from core.checks import winner_high_roles
from core.config_store import load_config
from cogs.private_strikes import is_manager

log=logging.getLogger('bot.winner_deadlines')


def marker(row):
    return f"Winner deadline #{row['id']}"


class WinnerDeadlines(commands.Cog):
    def __init__(self,bot):
        self.bot,self.db=bot,bot.db
        self.task=None
        # A blocked or missing early channel must not starve later deadlines.
        self._due_cursor=None
        self._archive_cursor=0

    async def cog_load(self):
        await self.db.execute_changed("UPDATE winner_ticket_deadlines SET state='uncertain' WHERE state='notifying'")
        await self.db.execute_changed("""UPDATE winner_deadline_archive_jobs SET state='controls_uncertain',
            last_error='Interrupted controls delivery; inspect manually',updated_at=? WHERE state='sending_controls'""",(now_epoch(),))
        self.task=asyncio.create_task(self.worker())

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass

    async def eligible(self,guild_id,channel_id):
        return await self.db.fetchone("""SELECT t.* FROM tickets t WHERE t.guild_id=? AND t.channel_id=?
            AND t.status='open' AND t.ticket_type='winner' AND t.is_test=0 AND t.reopened_manager_only=0
            AND EXISTS (SELECT 1 FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
              WHERE j.channel_id=t.channel_id AND j.winner_id=t.creator_id AND j.state='created' AND g.guild_id=t.guild_id)""",(str(guild_id),str(channel_id)))

    async def start(self,guild,channel,actor):
        tickets=self.bot.get_cog('Tickets')
        if not tickets:return 'Ticket service is unavailable; no deadline was started.'
        async with tickets._close_locks.setdefault(channel.id,asyncio.Lock()):
            ticket=await self.eligible(guild.id,channel.id)
            if not ticket:return 'Only an open real winner ticket is eligible; tests and manager-only recreations are excluded.'
            existing=await self.db.fetchone("""SELECT * FROM winner_ticket_deadlines WHERE guild_id=? AND ticket_id=?
                AND state IN ('notifying','uncertain','active','expired') AND closed_at IS NULL""",(str(guild.id),ticket['id']))
            if existing:return f"Deadline #{existing['id']} is already {existing['state']}; inspect its status before starting another."
            at=now_epoch()
            ident=await self.db.execute("""INSERT INTO winner_ticket_deadlines
                (guild_id,ticket_id,channel_id,winner_id,started_by,requested_at,due_at,state)
                VALUES(?,?,?,?,?,?,0,'notifying')""",(str(guild.id),ticket['id'],str(channel.id),ticket['creator_id'],str(actor.id),at))
            row=await self.db.fetchone('SELECT * FROM winner_ticket_deadlines WHERE id=?',(ident,))
            embed=discord.Embed(title='Winner ticket deadline',description=(
                'Please finish this winner ticket within two hours after this warning was posted. '
                'After that, it may be force-closed and recorded as ineligible for the reward. '
                'Closing before the deadline counts as completed.'),color=0xe67e22)
            embed.set_footer(text=marker(row))
            try:
                msg=await channel.send(content=f"<@{ticket['creator_id']}>",embed=embed,
                    allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[discord.Object(id=int(ticket['creator_id']))],replied_user=False))
                # Discord's message timestamp anchors the full two hours; a
                # delayed HTTP response does not shorten the winner's window.
                due=math.ceil(msg.created_at.timestamp())+2*60*60
                await self.db.execute_changed("UPDATE winner_ticket_deadlines SET state='active',notice_message_id=?,due_at=? WHERE id=? AND state='notifying'",(str(msg.id),due,ident))
            except Exception:
                await self.db.execute_changed("UPDATE winner_ticket_deadlines SET state='uncertain' WHERE id=? AND state='notifying'",(ident,))
                log.exception('Winner deadline %s notice delivery uncertain',ident)
                return f'Deadline #{ident} has NOT started: notice delivery is uncertain. Check the channel and use /winner-deadline resolve; do not retry blindly.'
            return f'Deadline #{ident} started; due <t:{due}:F>. This records eligibility but cannot control external reward fulfillment.'

    async def resolve(self,guild,channel,ident,message_id=None,cancel=False):
        tickets=self.bot.get_cog('Tickets')
        if not tickets:return 'Ticket service unavailable; nothing changed.'
        async with tickets._close_locks.setdefault(channel.id,asyncio.Lock()):
            row=await self.db.fetchone("SELECT * FROM winner_ticket_deadlines WHERE id=? AND guild_id=? AND channel_id=? AND state='uncertain'",(ident,str(guild.id),str(channel.id)))
            if not row:return 'No uncertain deadline with that ID in this channel.'
            if cancel:
                await self.db.execute_changed("UPDATE winner_ticket_deadlines SET state='cancelled',closed_at=? WHERE id=? AND state='uncertain'",(now_epoch(),ident))
                return 'Unconfirmed deadline cancelled. If its warning appeared, tell the winner it is not active before starting a new one.'
            if not message_id:return 'Provide the actual warning message ID, or cancel after inspecting the channel. No timer started.'
            if not await self.eligible(guild.id,channel.id):return 'Ticket is no longer an eligible open winner ticket; cancel the uncertain record.'
            try:msg=await channel.fetch_message(message_id)
            except discord.HTTPException:return 'Could not fetch that warning; nothing changed.'
            expected=marker(row)
            if (str(msg.author.id)!=str(self.bot.user.id) or not any(e.footer and e.footer.text==expected for e in msg.embeds)
                or 'within two hours after this warning was posted' not in ' '.join(e.description or '' for e in msg.embeds)
                or f"<@{row['winner_id']}>" not in (msg.content or '')):
                return 'That message does not match the original bot warning and deadline; nothing changed.'
            due=math.ceil(msg.created_at.timestamp())+2*60*60
            await self.db.execute_changed("UPDATE winner_ticket_deadlines SET state='active',notice_message_id=?,due_at=? WHERE id=? AND state='uncertain'",(str(msg.id),due,ident))
            return f"Original warning verified. Deadline #{ident} is active with its original due time <t:{due}:F>; if overdue, automatic closure may now proceed."

    async def pause_archive(self,guild,channel,ident,actor_id):
        tickets=self.bot.get_cog('Tickets')
        if not tickets:return 'Ticket service unavailable; nothing changed.'
        async with tickets._close_locks.setdefault(channel.id,asyncio.Lock()):
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    job=c.execute("""SELECT state FROM winner_deadline_archive_jobs WHERE deadline_id=? AND guild_id=? AND channel_id=?""",(ident,str(guild.id),str(channel.id))).fetchone()
                    if not job or job['state'] not in ('pending','applying','archived','sending_controls'):
                        c.rollback();return 'No active archive recovery job found; nothing changed.'
                    state='controls_uncertain' if job['state']=='sending_controls' else 'paused'
                    c.execute("UPDATE winner_deadline_archive_jobs SET state=?,last_error=?,updated_at=? WHERE deadline_id=? AND state=?",
                        (state,'Paused for manager review; inspect channel and controls before any manual action',now_epoch(),ident,job['state']))
                    c.execute("INSERT INTO winner_deadline_archive_actions(deadline_id,guild_id,actor_id,action,occurred_at) VALUES(?,?,?,'pause',?)",(ident,str(guild.id),str(actor_id),now_epoch()))
                    c.commit()
                except Exception:c.rollback();raise
            return 'Automatic archive recovery paused and audited. Inspect the channel and existing controls before posting or changing anything; an earlier Discord request may still have succeeded.'

    async def resolve_archive(self,guild,channel,ident,message_id,actor_id):
        """Record verified archive recovery; never edit or repost anything.

        A manager must first repair the channel or use ticket controls, then
        provide the existing bot-owned close message. The safety check is
        intentionally strict and the decision is audited atomically.
        """
        tickets=self.bot.get_cog('Tickets')
        if not tickets:return 'Ticket service unavailable; nothing changed.'
        async with tickets._close_locks.setdefault(channel.id,asyncio.Lock()):
            row=await self.db.fetchone("""SELECT d.*,t.status AS ticket_status,t.ticket_type,t.is_test,t.reopened_manager_only,
                t.creator_id,t.closed_at AS ticket_closed_at,t.reopened_at
                FROM winner_ticket_deadlines d JOIN tickets t ON t.id=d.ticket_id AND t.guild_id=d.guild_id
                WHERE d.id=? AND d.guild_id=? AND d.channel_id=? AND t.channel_id=d.channel_id""",(ident,str(guild.id),str(channel.id)))
            if not row or row['state']!='expired' or row['closed_at'] is None or not row['last_error']:
                return 'No expired deadline with an unconfirmed archive for this ticket.'
            if row['ticket_status']!='closed' or row['ticket_type']!='winner' or row['is_test'] or row['reopened_manager_only'] or row['creator_id']!=row['winner_id']:
                return 'Ticket identity or closed state changed; inspect manually. Nothing changed.'
            if row['reopened_at']:
                try:reopened=int(datetime.strptime(row['reopened_at'],'%Y-%m-%d %H:%M:%S UTC').replace(tzinfo=timezone.utc).timestamp())
                except (ValueError,TypeError):return 'Cannot verify the ticket reopen history; inspect manually.'
                if reopened>=row['closed_at']:return 'Ticket has been reopened since this deadline; inspect manually. Nothing changed.'
            later=await self.db.fetchone("""SELECT 1 FROM ticket_status_history WHERE guild_id=? AND ticket_id=? AND action='reopened'
                AND CAST(strftime('%s',replace(occurred_at,' UTC','')) AS INTEGER)>=? LIMIT 1""",(str(guild.id),row['ticket_id'],row['closed_at']))
            if later:return 'Ticket has been reopened since this deadline; inspect manually. Nothing changed.'
            jobs=await self.db.fetchall("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(str(channel.id),row['winner_id'],str(guild.id)))
            if len(jobs)!=1 or not jobs[0]['host_id'] or not str(jobs[0]['host_id']).isdigit():return 'Cannot verify the original winner and host; nothing changed.'
            host=jobs[0]['host_id']
            try:
                if not guild.chunked:await guild.chunk(cache=True)
                if not guild.chunked or not guild.me:return 'Cannot verify server members; nothing changed.'
                winner=await guild.fetch_member(int(row['winner_id']))
                first=await guild.fetch_channel(channel.id)
                if not isinstance(first,discord.TextChannel) or first.guild.id!=guild.id or first.id!=channel.id:
                    return 'Cannot verify the current ticket channel; nothing changed.'
                if not first.name.startswith('closed-') or not (first.topic or '').startswith('[CLOSED]'):
                    return 'The channel does not look archived. Secure it before resolving.'
                mine=first.permissions_for(guild.me);winner_perms=first.permissions_for(winner)
                if not mine.view_channel or not mine.manage_channels or first.permissions_for(guild.default_role).view_channel:
                    return 'The channel or bot access cannot be verified safely.'
                if winner.id!=guild.owner_id and not winner.guild_permissions.administrator and winner_perms.send_messages:
                    return 'The winner still has write access. Secure the archive before resolving.'
                cfg=await load_config(self.db,str(guild.id))
                high={str(role.id) for role in winner_high_roles(guild,cfg)}
                before=dump(snapshot(first.overwrites))
                if not winner_changes_safe(guild,before,before,high_role_ids=high,privileged_member_ids={row['winner_id'],host},strict=True):
                    return 'Winner archive permissions cannot be verified; repair and inspect them first.'
                message=await first.fetch_message(int(message_id))
                ids={child.custom_id for group in message.components for child in getattr(group,'children',[]) if getattr(child,'custom_id',None)}
                if (str(message.author.id)!=str(self.bot.user.id) or not any(e.title in (f"🔒 Ticket #{row['ticket_id']} closed",'Ticket controls') for e in message.embeds)
                    or not {'ticket:reopen','ticket:delete'}<=ids):
                    return 'That message is not a verified bot-owned ticket closure controls message.'
                second=await guild.fetch_channel(channel.id)
                cfg2=await load_config(self.db,str(guild.id));high2={str(role.id) for role in winner_high_roles(guild,cfg2)}
                if (not isinstance(second,discord.TextChannel) or second.guild.id!=guild.id or second.name!=first.name or second.topic!=first.topic
                    or second.category_id!=first.category_id or dump(snapshot(second.overwrites))!=before or high2!=high
                    or not winner_changes_safe(guild,before,before,high_role_ids=high2,privileged_member_ids={row['winner_id'],host},strict=True)):
                    return 'Permissions or staff policy changed during review; nothing changed.'
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,TypeError,KeyError):
                return 'Cannot completely verify Discord state; nothing changed.'
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    fresh_jobs=c.execute("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                        WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(str(channel.id),row['winner_id'],str(guild.id))).fetchall()
                    if len(fresh_jobs)!=1 or fresh_jobs[0]['host_id']!=host:
                        c.rollback();return 'Winner mapping changed during review; nothing changed.'
                    changed=c.execute("""UPDATE winner_ticket_deadlines SET last_error=NULL WHERE id=? AND guild_id=? AND channel_id=?
                        AND state='expired' AND closed_at=? AND last_error=? AND EXISTS (SELECT 1 FROM tickets t WHERE t.id=winner_ticket_deadlines.ticket_id
                        AND t.guild_id=winner_ticket_deadlines.guild_id AND t.channel_id=winner_ticket_deadlines.channel_id AND t.status='closed'
                        AND t.ticket_type='winner' AND t.is_test=0 AND t.reopened_manager_only=0 AND t.creator_id=winner_ticket_deadlines.winner_id
                        AND t.closed_at IS ? AND t.reopened_at IS ?)""",(ident,str(guild.id),str(channel.id),row['closed_at'],row['last_error'],row['ticket_closed_at'],row['reopened_at'])).rowcount
                    if not changed:c.rollback();return 'Ticket state changed during review; nothing changed.'
                    c.execute("""UPDATE winner_deadline_archive_jobs SET state='resolved',control_message_id=?,last_error=NULL,updated_at=?
                        WHERE deadline_id=? AND guild_id=? AND state NOT IN ('complete','resolved','cancelled')""",
                        (str(message_id),now_epoch(),ident,str(guild.id)))
                    c.execute("""INSERT INTO winner_deadline_archive_audit(deadline_id,guild_id,ticket_id,channel_id,actor_id,control_message_id,observed_overwrites,reviewed_at)
                        VALUES(?,?,?,?,?,?,?,?)""",(ident,str(guild.id),row['ticket_id'],str(channel.id),str(actor_id),str(message_id),before,now_epoch()))
                    c.commit()
                except Exception:c.rollback();raise
            return 'Archive and closure controls verified and audited. No Discord permissions or messages were changed.'

    async def run_due(self):
        tickets=self.bot.get_cog('Tickets')
        if not tickets:return
        async def page(cursor):
            after=cursor or (-1,-1)
            return await self.db.fetchall("""SELECT * FROM winner_ticket_deadlines WHERE state IN ('active','expired')
                AND closed_at IS NULL AND due_at<=? AND (due_at>? OR (due_at=? AND id>?))
                ORDER BY due_at,id LIMIT 50""",(now_epoch(),after[0],after[0],after[1]))
        rows=await page(self._due_cursor)
        if not rows and self._due_cursor is not None:
            self._due_cursor=None
            rows=await page(None)
        for row in rows:
            # Advance even if this row is temporarily unavailable or fails.
            self._due_cursor=(row['due_at'],row['id'])
            try:
                # Take the same lock as normal closure before committing expiry.
                # A closure already in progress before the deadline gets to
                # finish first; unavailable Discord channels still record expiry.
                async with tickets._close_locks.setdefault(int(row['channel_id']),asyncio.Lock()):
                    ticket=await self.eligible(row['guild_id'],row['channel_id'])
                    if not ticket or ticket['id']!=row['ticket_id'] or ticket['creator_id']!=row['winner_id']:
                        continue
                    await self.db.execute_changed("""UPDATE winner_ticket_deadlines SET state='expired'
                        WHERE id=? AND state='active' AND closed_at IS NULL AND due_at<=?""",(row['id'],now_epoch()))
                guild=self.bot.get_guild(int(row['guild_id']))
                channel=guild.get_channel(int(row['channel_id'])) if guild else None
                if not guild or not channel or not guild.me:
                    continue
                await tickets.close_ticket(guild,channel,guild.me,'Winner deadline expired',expected_deadline_id=row['id'])
            except asyncio.CancelledError:raise
            except Exception:log.exception('Could not close winner deadline %s; it will be retried',row['id'])

    async def run_archives(self):
        tickets=self.bot.get_cog('Tickets')
        if not tickets:return
        async def page(cursor):
            return await self.db.fetchall("""SELECT deadline_id,guild_id,channel_id FROM winner_deadline_archive_jobs
                WHERE state IN ('pending','applying','archived') AND deadline_id>? ORDER BY deadline_id LIMIT 50""",(cursor,))
        rows=await page(self._archive_cursor)
        if not rows and self._archive_cursor:
            self._archive_cursor=0;rows=await page(0)
        from core.winner_archive_service import WinnerArchive
        archive=WinnerArchive(self.bot)
        for row in rows:
            if getattr(getattr(self.bot,'runtime',None),'emergency',False):break
            self._archive_cursor=row['deadline_id']
            guild=self.bot.get_guild(int(row['guild_id']))
            if not guild:continue
            try:
                async with tickets._close_locks.setdefault(int(row['channel_id']),asyncio.Lock()):
                    await archive.resume(guild,row['deadline_id'])
            except asyncio.CancelledError:raise
            except Exception:log.exception('Winner archive %s recovery failed',row['deadline_id'])

    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    await self.run_due()
                    await self.run_archives()
            except asyncio.CancelledError:raise
            except Exception:log.exception('Winner deadline worker failed')
            await asyncio.sleep(30)


class WinnerDeadlineGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='winner-deadline',description='Manager-started winner ticket deadlines')
        self.bot,self.db=bot,bot.db

    @app_commands.command(name='start',description='Warn this real winner and start a two-hour deadline')
    async def start(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can start a deadline.',ephemeral=True)
        if not isinstance(interaction.channel,discord.TextChannel):return await interaction.response.send_message('Use this inside the winner ticket.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('WinnerDeadlines').start(interaction.guild,interaction.channel,interaction.user)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='status',description='Inspect winner deadlines for this ticket')
    async def status(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect deadlines.',ephemeral=True)
        rows=await self.db.fetchall('''SELECT d.*,j.state AS archive_state,j.last_error AS archive_error FROM winner_ticket_deadlines d
            LEFT JOIN winner_deadline_archive_jobs j ON j.deadline_id=d.id
            WHERE d.guild_id=? AND d.channel_id=? ORDER BY d.id DESC LIMIT 10''',(str(interaction.guild.id),str(interaction.channel.id)))
        text='\n'.join(f"#{r['id']} · {r['state']} · " + (f"due <t:{r['due_at']}:F>" if r['due_at'] else 'warning unconfirmed; no deadline') + f" · started by <@{r['started_by']}>" + (f" · archive {r['archive_state'] or 'unconfirmed'}: {r['archive_error'] or 'inspect and use /winner-deadline resolve-archive if needed'}" if r['last_error'] else '') for r in rows) or 'No deadlines recorded for this channel.'
        await interaction.response.send_message(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve',description='Resolve an unconfirmed winner deadline warning')
    @app_commands.describe(deadline_id='Deadline ID from status',message_id='ID of the original bot warning',cancel='Cancel the uncertain deadline after inspecting the channel')
    async def resolve(self,interaction:discord.Interaction,deadline_id:int,message_id:str=None,cancel:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve deadlines.',ephemeral=True)
        if not isinstance(interaction.channel,discord.TextChannel):return await interaction.response.send_message('Use this inside the winner ticket.',ephemeral=True)
        if cancel and message_id:return await interaction.response.send_message('Choose a message ID or cancel, not both.',ephemeral=True)
        if message_id and not message_id.isdigit():return await interaction.response.send_message('Message ID must be numeric.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('WinnerDeadlines').resolve(interaction.guild,interaction.channel,deadline_id,int(message_id) if message_id else None,cancel)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='pause-archive',description='Pause automatic archive recovery for manual inspection')
    @app_commands.describe(deadline_id='Deadline ID from status',confirm_pause='Confirm you will inspect the channel and controls')
    async def pause_archive(self,interaction:discord.Interaction,deadline_id:int,confirm_pause:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can pause archive recovery.',ephemeral=True)
        if not isinstance(interaction.channel,discord.TextChannel):return await interaction.response.send_message('Use this inside the closed winner ticket.',ephemeral=True)
        if not confirm_pause:return await interaction.response.send_message('Confirm you will inspect the channel and existing controls before changing anything.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('WinnerDeadlines').pause_archive(interaction.guild,interaction.channel,deadline_id,interaction.user.id)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-archive',description='Verify an expired winner ticket archive after manual inspection')
    @app_commands.describe(deadline_id='Deadline ID from status',control_message_id='ID of the existing closed-ticket controls message',confirm_review='Confirm you inspected and secured the archive')
    async def resolve_archive(self,interaction:discord.Interaction,deadline_id:int,control_message_id:str,confirm_review:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve an archive.',ephemeral=True)
        if not isinstance(interaction.channel,discord.TextChannel):return await interaction.response.send_message('Use this inside the closed winner ticket.',ephemeral=True)
        if not confirm_review or not control_message_id.isdigit():return await interaction.response.send_message('Inspect and secure the archive, provide the existing closed-controls message ID, and confirm review. No Discord permissions will be changed.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('WinnerDeadlines').resolve_archive(interaction.guild,interaction.channel,deadline_id,int(control_message_id),interaction.user.id)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
