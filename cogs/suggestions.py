"""Suggestions: public posts, one vote per member, and Manager+ review."""
from __future__ import annotations
import asyncio
import logging
import discord
from discord import app_commands
from discord.ext import commands
from core.checks import can_manage_config, is_owner_or_admin, is_manager_plus, manager_plus_roles
from core.config_store import load_config, save_config
from core.database import now_iso
from core.interaction_errors import SafeView, SafeModal

log = logging.getLogger('suggestions')

class SuggestionVoteView(SafeView):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    async def vote(self, interaction, vote):
        if interaction.guild is None or interaction.message is None or interaction.user.bot:
            return await interaction.response.send_message('This suggestion is unavailable.', ephemeral=True)
        cog = self.bot.get_cog('Suggestions')
        row = await cog.db.fetchone('SELECT * FROM suggestions WHERE guild_id=? AND message_id=?', (str(interaction.guild.id),str(interaction.message.id)))
        if not row:
            return await interaction.response.send_message('Suggestion not found.', ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with cog.locks.setdefault(row['id'], asyncio.Lock()):
            # One vote per user; pressing the same vote again removes it.
            async with cog.db._lock:
                conn = cog.db._conn
                existing = conn.execute('SELECT vote FROM suggestion_votes WHERE suggestion_id=? AND user_id=?', (row['id'],str(interaction.user.id))).fetchone()
                if existing and existing['vote'] == vote:
                    conn.execute('DELETE FROM suggestion_votes WHERE suggestion_id=? AND user_id=?', (row['id'],str(interaction.user.id)))
                    result = 'Your vote was removed.'
                else:
                    conn.execute('INSERT INTO suggestion_votes(suggestion_id,user_id,vote) VALUES(?,?,?) ON CONFLICT(suggestion_id,user_id) DO UPDATE SET vote=excluded.vote', (row['id'],str(interaction.user.id),vote))
                    result = 'Your vote was recorded.'
                conn.commit()
            await cog.refresh(row['id'], interaction.message)
        await interaction.followup.send(result, ephemeral=True)

    @discord.ui.button(label='Upvote', emoji='👍', style=discord.ButtonStyle.success, custom_id='suggestion:up')
    async def up(self, interaction, button): await self.vote(interaction,1)
    @discord.ui.button(label='Downvote', emoji='👎', style=discord.ButtonStyle.secondary, custom_id='suggestion:down')
    async def down(self, interaction, button): await self.vote(interaction,-1)


def review_channel_safe(guild, channel, cfg):
    # Reject visible non-manager roles and explicit non-manager member grants.
    # Administrators always bypass channel permissions in Discord.
    if channel.permissions_for(guild.default_role).view_channel:
        return False
    manager_ids = {str(r.id) for r in manager_plus_roles(guild,cfg)}
    for role in getattr(guild, 'roles', []):
        if role.id == guild.default_role.id or str(role.id) in manager_ids:
            continue
        if getattr(getattr(role, 'permissions', None), 'administrator', False):
            continue
        if channel.permissions_for(role).view_channel:
            return False
    for target, overwrite in getattr(channel, 'overwrites', {}).items():
        if overwrite.view_channel is not True:
            continue
        if str(target.id) in manager_ids or target.id == guild.me.id:
            continue
        if isinstance(target, discord.Member) and is_manager_plus(target,cfg):
            continue
        if isinstance(target, discord.Role) and getattr(target.permissions,'administrator',False):
            continue
        return False
    return True


class ReviewReason(SafeModal):
    def __init__(self, bot, suggestion_id, status):
        super().__init__(title=f"{status.title()} suggestion")
        self.bot, self.suggestion_id, self.status = bot, suggestion_id, status
        self.reason = discord.ui.TextInput(label='Reason', style=discord.TextStyle.paragraph, required=True, max_length=1000)
        self.add_item(self.reason)

    async def on_submit(self, interaction):
        if interaction.guild is None or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This action is for server members.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ can review suggestions.',ephemeral=True)
        reason=self.reason.value.strip()
        if not reason:
            return await interaction.response.send_message('A reason is required.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        result=await self.bot.get_cog('Suggestions').review(interaction.guild,self.suggestion_id,interaction.user,self.status,reason)
        await interaction.followup.send(result,ephemeral=True)


class SuggestionReviewView(SafeView):
    def __init__(self,bot):
        super().__init__(timeout=None)
        self.bot=bot

    async def start_review(self,interaction,status):
        if interaction.guild is None or interaction.message is None or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This action is for server members.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ can review suggestions.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM suggestions WHERE guild_id=? AND review_message_id=?',(str(interaction.guild.id),str(interaction.message.id)))
        if not row:
            return await interaction.response.send_message('Suggestion review not found.',ephemeral=True)
        if row['status'] in ('closed','denied'):
            return await interaction.response.send_message('This suggestion is already closed.',ephemeral=True)
        await interaction.response.send_modal(ReviewReason(self.bot,row['id'],status))

    @discord.ui.button(label='Accept', style=discord.ButtonStyle.success, custom_id='suggestion:accept')
    async def accept(self,interaction,button): await self.start_review(interaction,'approved')
    @discord.ui.button(label='Deny', style=discord.ButtonStyle.danger, custom_id='suggestion:deny')
    async def deny(self,interaction,button): await self.start_review(interaction,'denied')
    @discord.ui.button(label='Close', style=discord.ButtonStyle.secondary, custom_id='suggestion:close')
    async def close(self,interaction,button): await self.start_review(interaction,'closed')


class Suggestions(commands.Cog):
    def __init__(self, bot): self.bot, self.db, self.locks = bot, bot.db, {}

    async def embed(self, row):
        counts = await self.db.fetchone('SELECT SUM(vote=1) AS up, SUM(vote=-1) AS down FROM suggestion_votes WHERE suggestion_id=?', (row['id'],))
        embed=discord.Embed(title=f"Suggestion #{row['id']}", description=row['content'], color=0x5865f2)
        embed.add_field(name='Submitted by', value=f"<@{row['author_id']}>", inline=True)
        embed.add_field(name='Status', value=row['status'].title(), inline=True)
        embed.add_field(name='Votes', value=f"👍 {counts['up'] or 0}  ·  👎 {counts['down'] or 0}", inline=True)
        if row['reviewed_by']:
            embed.add_field(name='Reviewed by', value=f"<@{row['reviewed_by']}>", inline=True)
        if row['review_note']:
            embed.add_field(name='Review note', value=row['review_note'][:1000], inline=False)
        return embed

    async def refresh(self, suggestion_id, message=None):
        row = await self.db.fetchone('SELECT * FROM suggestions WHERE id=?', (suggestion_id,))
        if not row or not row['message_id']: return False
        try:
            if message is None:
                channel = self.bot.get_channel(int(row['channel_id'])) or await self.bot.fetch_channel(int(row['channel_id']))
                message = await channel.fetch_message(int(row['message_id']))
            await message.edit(embed=await self.embed(row), view=SuggestionVoteView(self.bot), allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            log.exception('Could not update suggestion %s', suggestion_id)
            return False

    async def refresh_review(self, row):
        if not row['review_channel_id'] or not row['review_message_id']:
            return False
        try:
            channel=self.bot.get_channel(int(row['review_channel_id'])) or await self.bot.fetch_channel(int(row['review_channel_id']))
            message=await channel.fetch_message(int(row['review_message_id']))
            embed=await self.embed(row)
            embed.title=f"Staff review · Suggestion #{row['id']}"
            await message.edit(embed=embed,view=None if row['status'] in ('denied','closed') else SuggestionReviewView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            log.exception('Could not update staff review for suggestion %s',row['id'])
            return False

    async def review(self,guild,suggestion_id,reviewer,status,reason):
        async with self.locks.setdefault(suggestion_id,asyncio.Lock()):
            row=await self.db.fetchone('SELECT * FROM suggestions WHERE id=? AND guild_id=? AND message_id IS NOT NULL',(suggestion_id,str(guild.id)))
            if not row: return 'Suggestion not found.'
            if row['status'] in ('denied','closed'):
                return 'This suggestion is already closed and cannot be reviewed again.'
            if row['status'] == status:
                return f'This suggestion is already {status}; no duplicate DM was sent.'
            await self.db.execute('UPDATE suggestions SET status=?,reviewed_by=?,review_note=? WHERE id=?',(status,str(reviewer.id),reason,suggestion_id))
            row=await self.db.fetchone('SELECT * FROM suggestions WHERE id=?',(suggestion_id,))
            public_ok=await self.refresh(suggestion_id)
            review_ok=await self.refresh_review(row) if row['review_message_id'] else False
            try:
                user=self.bot.get_user(int(row['author_id'])) or await self.bot.fetch_user(int(row['author_id']))
                embed=discord.Embed(title=f'Suggestion #{suggestion_id} {status}',description=f"Your suggestion in **{discord.utils.escape_markdown(guild.name)}** was **{status}**.\n\n**Reason:** {reason}",color=0x5865f2)
                embed.add_field(name='Suggestion',value=row['content'][:1000],inline=False)
                if row['channel_id'] and row['message_id']:
                    embed.add_field(name='Public post',value=f"https://discord.com/channels/{guild.id}/{row['channel_id']}/{row['message_id']}",inline=False)
                await user.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
                dm='DM sent.'
            except discord.HTTPException:
                log.warning('Could not DM suggestion result to %s',row['author_id'])
                dm='DM could not be delivered (the user may have DMs disabled).'
            warnings=[]
            if not public_ok: warnings.append('Public post could not be updated; check its channel/message permissions.')
            if not review_ok: warnings.append('Staff review post could not be updated or does not exist.')
            return f'Suggestion #{suggestion_id} marked {status}. {dm} ' + ' '.join(warnings)


class SuggestionGroup(app_commands.Group):
    def __init__(self, bot):
        super().__init__(name='suggestions', description='Submit and review suggestions')
        self.bot=bot

    @app_commands.command(name='channel', description='Set the public suggestions channel')
    async def channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not await can_manage_config(self.bot, interaction):
            return await interaction.response.send_message('Only Manager+ can configure the suggestions channel.', ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        cfg['channels']['suggestions_channel_id']=str(channel.id)
        await save_config(self.bot.db,str(interaction.guild.id),cfg)
        await interaction.response.send_message(f'Suggestions will be posted in {channel.mention}. Review its public visibility and bot permissions.',ephemeral=True)

    @app_commands.command(name='review-channel', description='Set the private Manager+ suggestion review channel')
    async def review_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not await can_manage_config(self.bot, interaction):
            return await interaction.response.send_message('Only Manager+ can configure the review channel.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not review_channel_safe(interaction.guild,channel,cfg):
            return await interaction.response.send_message('This channel is visible to everyone or a configured non-manager staff role. Select a private Manager+ channel.',ephemeral=True)
        cfg['channels']['suggestions_review_channel_id']=str(channel.id)
        await save_config(self.bot.db,str(interaction.guild.id),cfg)
        await interaction.response.send_message(f'Staff reviews will be sent to {channel.mention}. Review all other role and member overwrites manually.',ephemeral=True)

    @app_commands.command(name='submit', description='Submit a suggestion')
    @app_commands.describe(suggestion='Your suggestion (up to 1500 characters)')
    async def submit(self, interaction: discord.Interaction, suggestion: str):
        if interaction.guild is None or interaction.user.bot:
            return await interaction.response.send_message('Only server members can submit suggestions.', ephemeral=True)
        text=suggestion.strip()
        if not text or len(text)>1500:
            return await interaction.response.send_message('Enter a suggestion of 1–1500 characters.', ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id)); channel_id=cfg['channels'].get('suggestions_channel_id')
        channel = None
        if channel_id:
            try:
                channel = interaction.guild.get_channel(int(channel_id)) or await interaction.guild.fetch_channel(int(channel_id))
            except (ValueError, TypeError, discord.HTTPException):
                log.warning('Configured suggestions channel %s unavailable in guild %s',channel_id,interaction.guild.id)
        else:
            current = interaction.channel
            if isinstance(current,discord.TextChannel) and current.permissions_for(interaction.guild.default_role).view_channel:
                channel = current
        if not isinstance(channel,discord.TextChannel):
            return await interaction.followup.send('No usable suggestions channel was found. An administrator can set one with `/suggestions channel`; otherwise submit from a public text channel.',ephemeral=True)
        if channel.guild.id != interaction.guild.id:
            return await interaction.followup.send('The configured suggestions channel is not in this server.',ephemeral=True)
        if interaction.guild.me is None:
            return await interaction.followup.send('I cannot determine my server permissions. Restart the bot and try again.',ephemeral=True)
        permissions = channel.permissions_for(interaction.guild.me)
        if not all(getattr(permissions,p,False) for p in ('view_channel','send_messages','embed_links')):
            return await interaction.followup.send('I need View Channel, Send Messages and Embed Links in the suggestions channel.',ephemeral=True)
        review_id=cfg['channels'].get('suggestions_review_channel_id')
        try:
            review_channel = (interaction.guild.get_channel(int(review_id)) or await interaction.guild.fetch_channel(int(review_id))) if review_id else None
        except (ValueError,TypeError,discord.HTTPException):
            review_channel = None
        if not isinstance(review_channel,discord.TextChannel) or review_channel.guild.id != interaction.guild.id:
            return await interaction.followup.send('An administrator must set a private Manager+ review channel using `/suggestions review-channel` or `/config aio`.',ephemeral=True)
        if review_channel.id == channel.id or not review_channel_safe(interaction.guild,review_channel,cfg):
            return await interaction.followup.send('The staff review channel must be separate and private to Manager+. Ask an administrator to fix its permissions.',ephemeral=True)
        perms=review_channel.permissions_for(interaction.guild.me)
        if not all(getattr(perms,p,False) for p in ('view_channel','send_messages','embed_links','read_message_history')):
            return await interaction.followup.send('I need View Channel, Send Messages, Read History and Embed Links in the staff review channel.',ephemeral=True)
        sid=await self.bot.db.execute('INSERT INTO suggestions(guild_id,author_id,content,created_at) VALUES(?,?,?,?)',(str(interaction.guild.id),str(interaction.user.id),text,now_iso()))
        cog=self.bot.get_cog('Suggestions'); row=await self.bot.db.fetchone('SELECT * FROM suggestions WHERE id=?',(sid,))
        review_message = None
        try:
            review_embed=await cog.embed(row);review_embed.title=f'Staff review · Suggestion #{sid}'
            review_message=await review_channel.send(embed=review_embed,view=SuggestionReviewView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            await self.bot.db.execute('UPDATE suggestions SET review_channel_id=?,review_message_id=? WHERE id=?',(str(review_channel.id),str(review_message.id),sid))
            message=await channel.send(embed=await cog.embed(row),view=SuggestionVoteView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            await self.bot.db.execute('UPDATE suggestions SET message_id=?,channel_id=? WHERE id=?',(str(message.id),str(channel.id),sid))
        except discord.HTTPException:
            log.exception('Could not post suggestion %s in both channels',sid)
            await self.bot.db.execute("UPDATE suggestions SET status='failed' WHERE id=?",(sid,))
            if review_message is not None:
                try: await review_message.delete()
                except discord.HTTPException: log.warning('Could not remove incomplete suggestion review %s',sid)
            return await interaction.followup.send('Could not post to both channels. Check my permissions and the bot console.',ephemeral=True)
        await interaction.followup.send(f'Suggestion #{sid} posted in {channel.mention} and sent for staff review.',ephemeral=True)

    @app_commands.command(name='mine',description='Privately check the status of your suggestions')
    async def mine(self,interaction:discord.Interaction):
        if interaction.guild is None or interaction.user.bot:
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        rows=await self.bot.db.fetchall("""SELECT id,status,created_at FROM suggestions
            WHERE guild_id=? AND author_id=? ORDER BY id DESC LIMIT 10""",
            (str(interaction.guild.id),str(interaction.user.id)))
        lines=[]
        for row in rows:
            created=discord.utils.escape_mentions(' '.join(str(row['created_at'] or 'unknown').replace('`','').split())[:40])
            label=' '.join(str(row['status'] or 'unknown').replace('_',' ').split())[:40]
            lines.append(f"**Suggestion #{row['id']}** · {label} · submitted {created}")
        description='\n'.join(lines) or 'You have not submitted any suggestions in this server.'
        embed=discord.Embed(title='Your suggestions',description=description,color=discord.Color.blurple())
        embed.set_footer(text='Only your own status metadata is shown; suggestion content and vote details are omitted.')
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='queue',description='Privately list suggestions awaiting a Manager review')
    async def queue(self,interaction:discord.Interaction):
        if interaction.guild is None or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ can inspect the suggestion queue.',ephemeral=True)
        rows=await self.bot.db.fetchall("""SELECT id,author_id,created_at FROM suggestions
            WHERE guild_id=? AND status='pending' AND message_id IS NOT NULL
            ORDER BY id ASC LIMIT 21""",(str(interaction.guild.id),))
        shown=rows[:20]
        lines=[]
        for row in shown:
            author_id=str(row['author_id'] or '')
            author=author_id if author_id.isascii() and author_id.isdigit() and 1<=len(author_id)<=24 else 'unknown'
            created=discord.utils.escape_mentions(' '.join(str(row['created_at'] or 'unknown').replace('`','').split())[:40])
            lines.append(f"**Suggestion #{row['id']}** · author `{author}` · submitted {created}")
        description='\n'.join(lines) or 'No pending suggestions with a published post were found.'
        embed=discord.Embed(title='Pending suggestions',description=description,color=discord.Color.blurple())
        embed.set_footer(text='Use `/suggestions status` with a suggestion ID to review; suggestion text and voter data are not included.')
        if len(rows)>20:embed.set_footer(text='Showing the 20 oldest pending suggestions. '+embed.footer.text)
        await interaction.response.send_message(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='status', description='Review a suggestion (Manager+)')
    @app_commands.choices(status=[app_commands.Choice(name='Approved',value='approved'),app_commands.Choice(name='Denied',value='denied'),app_commands.Choice(name='Implemented',value='implemented'),app_commands.Choice(name='Pending',value='pending'),app_commands.Choice(name='Closed',value='closed')])
    async def status(self, interaction: discord.Interaction, suggestion_id: int, status: app_commands.Choice[str], note: str = ''):
        if interaction.guild is None or not isinstance(interaction.user,discord.Member):
            return await interaction.response.send_message('This command is for server members.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not is_manager_plus(interaction.user,cfg):
            return await interaction.response.send_message('Only Manager+ can review suggestions.',ephemeral=True)
        if len(note)>1000:
            return await interaction.response.send_message('The review note must be at most 1000 characters.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM suggestions WHERE id=? AND guild_id=? AND message_id IS NOT NULL',(suggestion_id,str(interaction.guild.id)))
        if not row: return await interaction.response.send_message('Suggestion not found.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        reason=note.strip() or 'No reason was provided.'
        result=await self.bot.get_cog('Suggestions').review(interaction.guild,suggestion_id,interaction.user,status.value,reason)
        await interaction.followup.send(result,ephemeral=True)
