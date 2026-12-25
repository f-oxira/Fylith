"""Persistent server events and registration controls."""
from __future__ import annotations
import asyncio
import logging
import secrets
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands
from core.config_store import load_config
from core.database import now_epoch
from core.interaction_errors import SafeView
from core.management_checks import manager, can_read_history

log = logging.getLogger('events')


def parse_event_time(value):
    for fmt in ('%Y-%m-%d %H:%M','%Y-%m-%dT%H:%M'):
        try:
            parsed=datetime.strptime(value.strip(), fmt).replace(tzinfo=timezone.utc)
            if parsed.year<1970:raise ValueError('Use a date in 1970 or later.')
            return int(parsed.timestamp())
        except ValueError as exc:
            if str(exc).startswith('Use a date'): raise
    raise ValueError('Use UTC date and time like 2027-01-30 18:00.')


def event_embed(row, count, marker=None):
    status = 'Ended' if row['status']=='ended' else ('Active' if row['starts_at'] <= now_epoch() else 'Upcoming')
    embed = discord.Embed(title=f"🎉 {row['title']}", description=row['description'], color=0x747f8d if status=='Ended' else 0x5865f2)
    embed.add_field(name='🎁 Prize',value=row['prize'],inline=True)
    embed.add_field(name='📅 Date & time',value=f"<t:{row['starts_at']}:F> · <t:{row['starts_at']}:R>",inline=True)
    embed.add_field(name='👥 Participants',value=str(count),inline=True)
    embed.add_field(name='📌 Status',value=status,inline=True)
    if row['winner_id']:
        embed.add_field(name='🏆 Winner',value=f"<@{row['winner_id']}>",inline=True)
    embed.set_footer(text=f"Event #{row['id']}" + (f" · {marker}" if marker else ''))
    return embed


class EventView(SafeView):
    def __init__(self, bot, *, ended=False):
        super().__init__(timeout=None)
        self.bot=bot
        for child in self.children:
            child.disabled=ended

    async def change(self, interaction, entering):
        if not interaction.guild or not interaction.message or getattr(interaction.user,'bot',False):
            return await interaction.response.send_message('This event is unavailable.',ephemeral=True)
        cog=self.bot.get_cog('Events')
        post=await cog.db.fetchone("SELECT event_id FROM managed_event_posts WHERE guild_id=? AND message_id=? AND state='posted'",(str(interaction.guild.id),str(interaction.message.id)))
        if not post:return await interaction.response.send_message('This event post is unavailable.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await cog.change_entry(interaction.guild.id,post['event_id'],interaction.user.id,entering)
        if result == 'joined': text='You joined the event.'
        elif result == 'left': text='You left the event.'
        elif result == 'duplicate': text='You are already registered.'
        elif result == 'missing': text='You are not registered.'
        else: text='This event has ended or is unavailable.'
        await interaction.followup.send(text,ephemeral=True)
        if result in ('joined','left'):
            await cog.refresh(post['event_id'])

    @discord.ui.button(label='JOIN EVENT',style=discord.ButtonStyle.success,emoji='🎟️',custom_id='event:join')
    async def join(self,interaction,button): await self.change(interaction,True)

    @discord.ui.button(label='Leave Event',style=discord.ButtonStyle.secondary,custom_id='event:leave')
    async def leave(self,interaction,button): await self.change(interaction,False)


class Events(commands.Cog):
    def __init__(self,bot):
        self.bot=bot;self.db=bot.db;self.locks={};self.task=None
    async def cog_load(self): self.task=asyncio.create_task(self.worker())
    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try: await self.task
            except asyncio.CancelledError: pass
    async def worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                if not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                    await self.advance()
                    pending=await self.db.fetchall("SELECT id FROM managed_event_posts WHERE state='posting' AND next_attempt<=? ORDER BY id LIMIT 10",(now_epoch(),))
                    for item in pending: await self.recover_post(item['id'])
                    rows=await self.db.fetchall("SELECT DISTINCT event_id FROM managed_event_posts WHERE state='posted' AND dirty=1 LIMIT 25")
                    for row in rows: await self.refresh(row['event_id'])
            except asyncio.CancelledError: raise
            except Exception: log.exception('Event update worker failed')
            await asyncio.sleep(30)
    async def advance(self):
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                ids=[r[0] for r in c.execute("SELECT id FROM managed_events WHERE status='upcoming' AND starts_at<=?",(now_epoch(),))]
                for event_id in ids:
                    c.execute("UPDATE managed_events SET status='active',revision=revision+1 WHERE id=? AND status='upcoming'",(event_id,))
                    c.execute("UPDATE managed_event_posts SET dirty=1 WHERE event_id=? AND state='posted'",(event_id,))
                c.commit()
            except Exception: c.rollback();raise
    async def change_entry(self,guild_id,event_id,user_id,entering):
        async with self.locks.setdefault(int(event_id),asyncio.Lock()):
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    event=c.execute("SELECT status FROM managed_events WHERE id=? AND guild_id=?",(int(event_id),str(guild_id))).fetchone()
                    if not event or event['status']=='ended': c.rollback();return 'ended'
                    if entering:
                        changed=c.execute('INSERT OR IGNORE INTO managed_event_entries(event_id,guild_id,user_id,joined_at) VALUES(?,?,?,?)',(int(event_id),str(guild_id),str(user_id),now_epoch())).rowcount
                        result='joined' if changed else 'duplicate'
                    else:
                        changed=c.execute('DELETE FROM managed_event_entries WHERE event_id=? AND guild_id=? AND user_id=?',(int(event_id),str(guild_id),str(user_id))).rowcount
                        result='left' if changed else 'missing'
                    if changed:
                        c.execute('UPDATE managed_events SET revision=revision+1 WHERE id=?',(event_id,))
                        c.execute("UPDATE managed_event_posts SET dirty=1 WHERE event_id=? AND state='posted'",(event_id,))
                    c.commit();return result
                except Exception:c.rollback();raise
    async def refresh(self,event_id):
        async with self.locks.setdefault(int(event_id),asyncio.Lock()):
            row=await self.db.fetchone('SELECT * FROM managed_events WHERE id=?',(int(event_id),))
            if not row:return
            count=(await self.db.fetchone('SELECT COUNT(*) n FROM managed_event_entries WHERE event_id=?',(int(event_id),)))['n']
            posts=await self.db.fetchall("SELECT * FROM managed_event_posts WHERE event_id=? AND state='posted' AND dirty=1",(int(event_id),))
            guild=self.bot.get_guild(int(row['guild_id']))
            if not guild:return
            for post in posts:
                try:
                    channel=guild.get_channel(int(post['channel_id'])) or await guild.fetch_channel(int(post['channel_id']))
                    message=await channel.fetch_message(int(post['message_id']))
                    if message.author.id != self.bot.user.id: raise RuntimeError('Event message no longer belongs to the bot')
                    await message.edit(embed=event_embed(row,count,post['marker']),view=EventView(self.bot,ended=row['status']=='ended'),allowed_mentions=discord.AllowedMentions.none())
                    await self.db.execute_changed("UPDATE managed_event_posts SET dirty=0 WHERE id=? AND state='posted' AND EXISTS(SELECT 1 FROM managed_events WHERE id=? AND revision=?)",(post['id'],event_id,row['revision']))
                except (discord.HTTPException,RuntimeError):
                    log.warning('Could not update event post %s; it remains queued for retry',post['id'])
    async def recover_post(self,post_id):
        post=await self.db.fetchone("SELECT * FROM managed_event_posts WHERE id=? AND state='posting'",(post_id,))
        if not post:return False
        async with self.locks.setdefault(int(post['event_id']),asyncio.Lock()):
            post=await self.db.fetchone("SELECT * FROM managed_event_posts WHERE id=? AND state='posting'",(post_id,))
            if not post:return True
            guild=self.bot.get_guild(int(post['guild_id']))
            if not guild:
                await self.db.execute_changed("UPDATE managed_event_posts SET next_attempt=? WHERE id=? AND state='posting'",(now_epoch()+300,post_id))
                return False
            try:
                channel=guild.get_channel(int(post['channel_id'])) or await guild.fetch_channel(int(post['channel_id']))
                if not can_read_history(guild,channel):raise RuntimeError('Cannot verify event channel history')
                matches=[]
                async for message in channel.history(limit=None):
                    if message.author.id==self.bot.user.id and any(getattr(e.footer,'text',None)==f"Event #{post['event_id']} · {post['marker']}" for e in message.embeds):matches.append(message)
                if len(matches)!=1:
                    await self.db.execute_changed("UPDATE managed_event_posts SET next_attempt=? WHERE id=? AND state='posting'",(now_epoch()+300,post_id))
                    return False
                await self.db.execute_changed("UPDATE managed_event_posts SET message_id=?,state='posted',dirty=1 WHERE id=? AND state='posting'",(str(matches[0].id),post_id))
                return True
            except (discord.HTTPException,RuntimeError):
                await self.db.execute_changed("UPDATE managed_event_posts SET next_attempt=? WHERE id=? AND state='posting'",(now_epoch()+300,post_id))
                log.warning('Could not reconcile pending event post %s',post_id)
                return False

    async def post(self,guild,channel,event_id,*,confirm_absent=False):
        async with self.locks.setdefault(int(event_id),asyncio.Lock()):
            row=await self.db.fetchone('SELECT * FROM managed_events WHERE id=? AND guild_id=?',(int(event_id),str(guild.id)))
            if not row or row['status']=='ended':return 'Event not found or already ended.'
            pending=await self.db.fetchone("SELECT * FROM managed_event_posts WHERE event_id=? AND channel_id=? AND state='posting' ORDER BY id LIMIT 1",(event_id,str(channel.id)))
            if pending:
                # A previous API response may have been lost; inspect history, never blindly duplicate.
                try:
                    if not can_read_history(guild,channel):raise RuntimeError('Cannot verify event channel history')
                    matches=[]
                    async for msg in channel.history(limit=None):
                        if msg.author.id==self.bot.user.id and any(getattr(e.footer,'text',None)==f"Event #{event_id} · {pending['marker']}" for e in msg.embeds):matches.append(msg)
                    if len(matches)==1:
                        msg=matches[0]
                        await self.db.execute_changed("UPDATE managed_event_posts SET message_id=?,state='posted',dirty=1 WHERE id=? AND state='posting'",(str(msg.id),pending['id']))
                        return f'Event #{event_id} recovered an existing post. Its controls will refresh shortly.'
                    if len(matches)!=0 or not confirm_absent:
                        return f"Event #{event_id}: an earlier post is uncertain ({len(matches)} matching posts). Inspect the channel; if no post exists, run /event announce with confirm_absent:true. No new post was sent."
                    await self.db.execute_changed("DELETE FROM managed_event_posts WHERE id=? AND state='posting'",(pending['id'],))
                except (discord.HTTPException,RuntimeError):
                    return f'Event #{event_id}: could not check channel history. No new post was sent.'
            marker='event-post:'+secrets.token_hex(8)
            post_id=await self.db.execute("INSERT INTO managed_event_posts(event_id,guild_id,channel_id,marker,state,dirty) VALUES(?,?,?,?,'posting',1)",(int(event_id),str(guild.id),str(channel.id),marker))
            count=(await self.db.fetchone('SELECT COUNT(*) n FROM managed_event_entries WHERE event_id=?',(event_id,)))['n']
            try:
                msg=await channel.send(embed=event_embed(row,count,marker),view=EventView(self.bot),allowed_mentions=discord.AllowedMentions.none())
                await self.db.execute_changed("UPDATE managed_event_posts SET message_id=?,state='posted',dirty=CASE WHEN EXISTS(SELECT 1 FROM managed_events WHERE id=? AND revision=?) THEN 0 ELSE 1 END WHERE id=? AND state='posting'",(str(msg.id),event_id,row['revision'],post_id))
            except (discord.Forbidden,discord.NotFound):
                await self.db.execute_changed("DELETE FROM managed_event_posts WHERE id=? AND state='posting'",(post_id,))
                return f'Event #{event_id} was saved, but Discord denied the post. Check channel permissions and use /event announce to post it.'
            except Exception:
                log.exception('Event post %s could not be confirmed',post_id)
                return f'Event #{event_id} was saved, but the post was not confirmed. Run /event announce in this channel to check for the existing post; do not post a duplicate blindly.'
            return f'Event #{event_id} posted in {channel.mention}.'
    async def end_event(self,guild_id,event_id,winner_id):
        async with self.locks.setdefault(int(event_id),asyncio.Lock()):
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    changed=c.execute("UPDATE managed_events SET status='ended',revision=revision+1,ended_at=?,winner_id=? WHERE id=? AND guild_id=? AND status!='ended'",(now_epoch(),str(winner_id) if winner_id else None,int(event_id),str(guild_id))).rowcount
                    if changed:c.execute("UPDATE managed_event_posts SET dirty=1 WHERE event_id=? AND state='posted'",(int(event_id),))
                    c.commit();return bool(changed)
                except Exception:c.rollback();raise


class EventGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='event',description='Create and manage server events');self.bot=bot
    async def authorised(self,interaction):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return False
        return manager(interaction.user,await load_config(self.bot.db,str(interaction.guild.id)))
    @app_commands.command(name='create',description='Create and post an event')
    @app_commands.describe(date_time='UTC time: YYYY-MM-DD HH:MM',title='Event title',description='Event description',prize='Event prize')
    async def create(self,interaction:discord.Interaction,title:str,description:str,prize:str,date_time:str):
        if not await self.authorised(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can manage events.',ephemeral=True)
        title,description,prize=title.strip(),description.strip(),prize.strip()
        if not (1<=len(title)<=100 and 1<=len(description)<=1500 and 1<=len(prize)<=256):return await interaction.response.send_message('Use a title up to 100 characters, description up to 1,500 and prize up to 256.',ephemeral=True)
        try: starts=parse_event_time(date_time)
        except ValueError as exc:return await interaction.response.send_message(str(exc),ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        event_id=await self.bot.db.execute("INSERT INTO managed_events(guild_id,title,description,prize,starts_at,status,creator_id,created_at) VALUES(?,?,?,?,?,?,?,?)",(str(interaction.guild.id),title,description,prize,starts,'active' if starts<=now_epoch() else 'upcoming',str(interaction.user.id),now_epoch()))
        result=await self.bot.get_cog('Events').post(interaction.guild,interaction.channel,event_id)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='announce',description='Post another announcement for an event')
    @app_commands.describe(confirm_absent='Only true after checking the channel for an uncertain previous post')
    async def announce(self,interaction:discord.Interaction,event_id:int,channel:discord.TextChannel=None,confirm_absent:bool=False):
        if not await self.authorised(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can manage events.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('Events').post(interaction.guild,channel or interaction.channel,event_id,confirm_absent=confirm_absent)
        await interaction.followup.send(result,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='list',description='List active and upcoming events')
    async def list_events(self,interaction:discord.Interaction,page:app_commands.Range[int,1]=1):
        if not interaction.guild:return await interaction.response.send_message('Server only.',ephemeral=True)
        rows=await self.bot.db.fetchall("SELECT * FROM managed_events WHERE guild_id=? AND status!='ended' ORDER BY starts_at,id LIMIT 10 OFFSET ?",(str(interaction.guild.id),(page-1)*10))
        lines=[f"**#{r['id']} · {discord.utils.escape_mentions(r['title'])}** — <t:{r['starts_at']}:F> · {'Active' if r['starts_at']<=now_epoch() else 'Upcoming'}" for r in rows]
        embed=discord.Embed(title=f'🎉 Events · page {page}',description='\n'.join(lines) or 'No events on this page.',color=0x5865f2)
        await interaction.response.send_message(embed=embed,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='mine',description='Privately list events you have joined')
    async def mine(self,interaction:discord.Interaction):
        if not interaction.guild or getattr(interaction.user,'bot',False):
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        rows=await self.bot.db.fetchall("""SELECT e.id,e.title,e.starts_at,e.status FROM managed_event_entries AS entry
            JOIN managed_events AS e ON e.id=entry.event_id AND e.guild_id=entry.guild_id
            WHERE e.guild_id=? AND entry.guild_id=? AND entry.user_id=? AND e.status IN ('upcoming','active')
            ORDER BY e.starts_at ASC,e.id ASC LIMIT 21""",
            (str(interaction.guild.id),str(interaction.guild.id),str(interaction.user.id)))
        lines=[]
        for row in rows[:20]:
            title=discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(str(row['title'] or 'Untitled').split())))[:100]
            try:when=f"<t:{int(row['starts_at'])}:F>"
            except (TypeError,ValueError):when='time unavailable'
            state='Upcoming' if row['status']=='upcoming' else 'Active'
            lines.append(f"**#{row['id']} · {title}** — {when} · {state}")
        description='\n'.join(lines) or 'You are not registered for any active or upcoming events in this server.'
        truncated=len(description)>3900
        if truncated:
            description=description[:3890]
            if '\n' in description:description=description.rsplit('\n',1)[0]
            description=description.rstrip()+'…'
        embed=discord.Embed(title='Events you have joined',description=description,color=0x5865f2)
        if len(rows)>20 or truncated:
            embed.set_footer(text='Showing the next 20 events by start time.' if len(rows)>20 else 'Some event details were truncated to fit Discord’s embed limit.')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='players',description='View registered participants (Manager+)')
    async def players(self,interaction:discord.Interaction,event_id:int,page:app_commands.Range[int,1]=1):
        if not await self.authorised(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can view participants.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM managed_events WHERE id=? AND guild_id=?',(event_id,str(interaction.guild.id)))
        if not row:return await interaction.response.send_message('Event not found.',ephemeral=True)
        count=(await self.bot.db.fetchone('SELECT COUNT(*) n FROM managed_event_entries WHERE event_id=?',(event_id,)))['n']
        entries=await self.bot.db.fetchall('SELECT user_id FROM managed_event_entries WHERE event_id=? ORDER BY joined_at,user_id LIMIT 40 OFFSET ?',(event_id,(page-1)*40))
        embed=discord.Embed(title=f"👥 Event #{event_id} · {row['title']}",description='\n'.join(f"<@{e['user_id']}>" for e in entries) or 'No participants on this page.',color=0x5865f2)
        embed.set_footer(text=f'{count} total · page {page}')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
    @app_commands.command(name='end',description='End an event and optionally announce a winner')
    async def end(self,interaction:discord.Interaction,event_id:int,winner:discord.Member=None):
        if not await self.authorised(interaction):return await interaction.response.send_message('Only Manager+ or Discord administrators can manage events.',ephemeral=True)
        if winner is not None and winner.bot:return await interaction.response.send_message('Choose a member, not a bot.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        cog=self.bot.get_cog('Events')
        if not await cog.end_event(interaction.guild.id,event_id,winner.id if winner else None):return await interaction.followup.send('Event not found or already ended.',ephemeral=True)
        uncertain=await self.bot.db.fetchall("SELECT id FROM managed_event_posts WHERE event_id=? AND state='posting'",(event_id,))
        for item in uncertain: await cog.recover_post(item['id'])
        await cog.refresh(event_id)
        pending=(await self.bot.db.fetchone("SELECT COUNT(*) n FROM managed_event_posts WHERE event_id=? AND (state='posting' OR (state='posted' AND dirty=1))",(event_id,)))['n']
        warning = ' Some event posts could not be updated yet and will be retried.' if pending else ''
        if winner:
            # Announce once in the original event channel; never auto-retry an uncertain send.
            original=await self.bot.db.fetchone("SELECT channel_id FROM managed_event_posts WHERE event_id=? AND state='posted' ORDER BY id LIMIT 1",(event_id,))
            event=await self.bot.db.fetchone('SELECT title FROM managed_events WHERE id=? AND guild_id=?',(event_id,str(interaction.guild.id)))
            try:
                if not original:raise RuntimeError('No confirmed event post')
                channel=interaction.guild.get_channel(int(original['channel_id'])) or await interaction.guild.fetch_channel(int(original['channel_id']))
                await channel.send(f"🏆 Winner of **{discord.utils.escape_mentions(event['title'])}**: {winner.mention}!",allowed_mentions=discord.AllowedMentions(everyone=False,roles=False,users=[winner],replied_user=False))
            except Exception:
                log.warning('Could not confirm winner announcement for event %s',event_id)
                warning += ' The separate winner announcement could not be confirmed; check the original event channel before posting manually.'
        await interaction.followup.send(f'Event #{event_id} ended.' + (f' Winner: {winner.mention}.' if winner else ' No winner was announced.') + warning,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
