"""Staff-only, physically separate real test-ticket panel and channels."""
import asyncio
import logging
import sqlite3
import uuid
import discord
from discord import app_commands, ui
from discord.ext import commands
from core.checks import manager_plus_roles, winner_high_roles
from core.config_store import load_config
from core.database import now_epoch, now_iso
from core.interaction_errors import SafeView, SafeModal
from core.ticket_permissions import category_ticket_overwrites, grant_ticket_access
from core.category_refresh import snapshot as category_overwrite_snapshot, dump as dump_category_snapshot
from core.blacklists import blocked_by_role
from core.utils import unique_channel_name
from cogs.private_strikes import is_manager
from cogs.tickets import can_manage_ticket, OpenTicketView, TicketModal, make_ticket_welcome, ticket_channel_base_name

log=logging.getLogger('bot.test_tickets')


def live_category_ids(cfg):
    channels=cfg['channels']
    return {str(channels.get(k)) for k in ('general_ticket_category_id','staff_report_category_id','winner_ticket_category_id','reopen_ticket_category_id')} | set(channels.get('ticket_move_category_ids',[]))


class TestModal(SafeModal, title='Open an isolated TEST ticket'):
    subject=ui.TextInput(label='Test subject',max_length=80)
    detail=ui.TextInput(label='Test details (do not use real sensitive data)',style=discord.TextStyle.paragraph,max_length=1000)
    def __init__(self,bot,kind):
        super().__init__();self.bot,self.kind=bot,kind
    async def on_submit(self,interaction):
        await self.bot.get_cog('TestTickets').create(interaction,self.kind,str(self.subject),str(self.detail))


class TestPanelButton(ui.Button):
    def __init__(self,bot,kind,label):
        super().__init__(label=label,style=discord.ButtonStyle.secondary,custom_id='test-ticket:'+kind)
        self.bot,self.kind=bot,kind
    async def callback(self,interaction):
        if not interaction.guild or not isinstance(interaction.user,discord.Member):return await interaction.response.send_message('Server members only.',ephemeral=True)
        cfg=await load_config(self.bot.db,str(interaction.guild.id))
        if not can_manage_ticket(interaction.user,cfg):return await interaction.response.send_message('Only authorised staff can use the test panel.',ephemeral=True)
        row=await self.bot.db.fetchone('SELECT * FROM test_ticket_settings WHERE guild_id=?',(str(interaction.guild.id),))
        if not row or str(interaction.channel_id)!=row['panel_channel_id'] or str(interaction.message.id)!=row['panel_message_id']:
            return await interaction.response.send_message('This test panel is no longer active.',ephemeral=True)
        if self.kind=='winner':
            # Live winner tickets are created by giveaways, not from a form.
            return await interaction.response.send_modal(TestModal(self.bot,self.kind))
        # Mirror the live panel's early check as well as rechecking at submit:
        # a blacklist may change while a modal is open.
        blocked=await self.bot.db.fetchone('SELECT 1 FROM ticket_blacklist WHERE guild_id=? AND user_id=?',(str(interaction.guild.id),str(interaction.user.id)))
        if blocked or await blocked_by_role(self.bot.db,str(interaction.guild.id),'ticket',interaction.user):
            return await interaction.response.send_message('You are blacklisted from this action.',ephemeral=True)
        key='panel_message_general' if self.kind=='general' else 'panel_message_staff'
        panel_id=cfg['tickets'].get(key)
        rows=await self.bot.db.fetchall('SELECT * FROM ticket_panel_questions WHERE guild_id=? AND message_id=? ORDER BY position',(str(interaction.guild.id),str(panel_id))) if panel_id else []
        await interaction.response.send_modal(TicketModal(self.kind,self.bot,rows if rows else None,test=True))


class TestPanelView(SafeView):
    def __init__(self,bot):
        super().__init__(timeout=None)
        for kind,label in [('general','TEST Support'),('staff_report','TEST Staff report'),('winner','TEST Giveaway winner')]:
            self.add_item(TestPanelButton(bot,kind,label))


class TestTickets(commands.Cog):
    def __init__(self,bot):self.bot,self.db=bot,bot.db;self.locks={}
    async def cog_load(self):
        await self.db.execute_changed("UPDATE test_ticket_jobs SET state='uncertain' WHERE state='creating'")
    async def create(self,interaction,kind,subject,detail):
        guild,user=interaction.guild,interaction.user
        if not guild or not isinstance(user,discord.Member):return await interaction.response.send_message('Server members only.',ephemeral=True)
        cfg=await load_config(self.db,str(guild.id))
        if not can_manage_ticket(user,cfg):return await interaction.response.send_message('Only authorised staff may create test tickets.',ephemeral=True)
        settings=await self.db.fetchone('SELECT * FROM test_ticket_settings WHERE guild_id=?',(str(guild.id),))
        if not settings:return await interaction.response.send_message('Ask a manager to configure the separate test panel.',ephemeral=True)
        if kind not in ('general','staff_report','winner'):return await interaction.response.send_message('Unknown test type.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.locks.setdefault((guild.id,user.id),asyncio.Lock()):
            settings=await self.db.fetchone('SELECT * FROM test_ticket_settings WHERE guild_id=?',(str(guild.id),))
            cfg=await load_config(self.db,str(guild.id))
            if kind != 'winner':
                blocked=await self.db.fetchone('SELECT 1 FROM ticket_blacklist WHERE guild_id=? AND user_id=?',(str(guild.id),str(user.id)))
                if blocked or await blocked_by_role(self.db,str(guild.id),'ticket',user):
                    return await interaction.followup.send('You are blacklisted from this action.',ephemeral=True)
                limit=int(cfg['tickets'].get('max_tickets_per_user',1))
                count=await self.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id=? AND creator_id=? AND status='open' AND is_test=1",(str(guild.id),str(user.id)))
                if count['c']>=limit:
                    return await interaction.followup.send(f'You have reached the test-only limit of {limit} open ticket(s), matching the live per-user limit.',ephemeral=True)
            category=guild.get_channel(int(settings['category_id'])) if settings else None
            if not isinstance(category,discord.CategoryChannel) or category.guild.id!=guild.id or str(category.id) in live_category_ids(cfg):
                return await interaction.followup.send('The test category is missing or overlaps a live category. Ask a manager to fix the test configuration.',ephemeral=True)
            if not guild.me:return await interaction.followup.send('Bot member unavailable.',ephemeral=True)
            try:
                if not guild.chunked:await guild.chunk(cache=True)
                if not guild.chunked:raise ValueError('Cannot verify members; enable Server Members intent.')
                category_baseline=dump_category_snapshot(category_overwrite_snapshot(category_ticket_overwrites(guild,category)))
                if kind=='staff_report':
                    # A shared test category can contain staff; a report must not.
                    # Unlike support tests, report overwrites are deliberately stricter than the parent.
                    lower=set(cfg['roles']['staff_team_role_ids']+cfg['roles']['high_staff_role_ids'])-set(cfg['roles']['manager_role_ids'])
                    managers=[r for r in manager_plus_roles(guild,cfg) if str(r.id) not in lower and r.id!=guild.default_role.id]
                    if not managers:raise ValueError('Configure at least one Manager role before testing staff reports.')
                    overwrites={guild.default_role:discord.PermissionOverwrite(view_channel=False)}
                    for role in managers:overwrites[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
                else:
                    overwrites=category_ticket_overwrites(guild,category)
                    if kind=='winner':
                        high={str(r.id) for r in winner_high_roles(guild,cfg)}
                        for role,ow in list(overwrites.items()):
                            if isinstance(role,discord.Role) and role.id!=guild.default_role.id and str(role.id) not in high and category.permissions_for(role).view_channel:
                                ow.send_messages=False
                            elif not isinstance(role,discord.Role) and role.id not in (user.id,guild.me.id) and ow.send_messages is True:
                                member=guild.get_member(role.id)
                                if not member or not any(str(r.id) in high for r in member.roles):ow.send_messages=False
                        for member in guild.members:
                            if member.id in (user.id,guild.me.id) or any(str(r.id) in high for r in member.roles):continue
                            if category.permissions_for(member).view_channel:grant_ticket_access(overwrites,member,send_messages=False)
                grant_ticket_access(overwrites,user,view_channel=True,send_messages=True,read_message_history=True,embed_links=True,attach_files=True)
                grant_ticket_access(overwrites,guild.me,view_channel=True,send_messages=True,read_message_history=True,embed_links=True,attach_files=True)
                if len(overwrites)>100:raise ValueError('Too many permission overwrites for a safe test ticket.')
            except (ValueError,discord.HTTPException,discord.ClientException,asyncio.TimeoutError) as exc:
                return await interaction.followup.send(f'Could not safely prepare test permissions: {exc}',ephemeral=True)
            base=f'winner-{user.name}' if kind=='winner' else ticket_channel_base_name(cfg,user,kind)
            name=await unique_channel_name(guild,'test-'+base)
            marker='test-ticket:'+uuid.uuid4().hex
            try:
                job=await self.db.execute("INSERT INTO test_ticket_jobs(guild_id,user_id,kind,category_id,marker,state,created_at) VALUES(?,?,?,?,?,'creating',?)",(str(guild.id),str(user.id),kind,str(category.id),marker,now_epoch()))
            except sqlite3.IntegrityError:
                return await interaction.followup.send('An earlier test channel creation is unresolved. Ask a manager to check /test-tickets jobs before trying again.',ephemeral=True)
            try:
                channel=await guild.create_text_channel(name=name,category=category,overwrites=overwrites,topic=marker,reason=f'Isolated test ticket by {user.id}')
                await self.db.execute_changed("UPDATE test_ticket_jobs SET channel_id=? WHERE id=? AND state='creating'",(str(channel.id),job))
                async with self.db._lock:
                    c=self.db._conn
                    try:
                        c.execute('BEGIN IMMEDIATE')
                        host=str(user.id) if kind=='winner' else None
                        # Simulated host is also the opener, so self-claim is forbidden.
                        tid=c.execute("""INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,category_id,subject,status,created_at,is_test,staff_id,claim_by,claim_at,claim_reason)
                            VALUES(?,?,?,?,?,?,'open',?,1,NULL,NULL,NULL,NULL)""",(str(guild.id),str(channel.id),kind,str(user.id),str(category.id),'[TEST] '+subject[:80],now_iso())).lastrowid
                        c.execute('INSERT INTO test_ticket_metadata(ticket_id,channel_id,host_id) VALUES(?,?,?)',(tid,str(channel.id),host))
                        c.execute('INSERT INTO ticket_category_refresh(ticket_id,guild_id,channel_id,category_id,baseline,updated_at) VALUES(?,?,?,?,?,?)',(tid,str(guild.id),str(channel.id),str(category.id),category_baseline,now_epoch()))
                        c.execute("UPDATE test_ticket_jobs SET state='created' WHERE id=? AND state='creating'",(job,));c.commit()
                    except Exception:c.rollback();raise
            except Exception:
                await self.db.execute_changed("UPDATE test_ticket_jobs SET state='uncertain' WHERE id=? AND state='creating'",(job,))
                log.exception('Test ticket job %s uncertain',job)
                return await interaction.followup.send(f'Test creation #{job} is unconfirmed. A channel may exist; ask a manager to inspect /test-tickets jobs before retrying.',ephemeral=True)
            if kind in ('general','staff_report'):
                embed=make_ticket_welcome(tid,subject,detail,user,kind,test=True)
            else:
                # Mirror the real winner welcome while making simulated data unmistakable.
                from cogs.giveaways import Giveaways
                fake={'id':0,'prize':'TEST prize — no real reward','host_id':str(user.id),'host_name':user.name,'winner_count':1}
                _,embed=Giveaways.winner_welcome(fake,str(user.id))
                embed.title='🧪 TEST '+embed.title
                embed.add_field(name='🧪 TEST ONLY',value='Simulated winner and host; no real giveaway or prize.\n'+detail[:900],inline=False)
                embed.set_footer(text=f'TEST ONLY · ticket #{tid} · no real giveaway')
            try:
                await channel.send(embed=embed,view=OpenTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                return await interaction.followup.send(f'TEST ticket {channel.mention} was created, but its welcome message is unconfirmed. Check it before resending; staff can use slash commands.',ephemeral=True)
            await interaction.followup.send(f'TEST ticket created: {channel.mention} · #{tid}. No real prize is involved.',ephemeral=True)


class TestTicketsGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='test-tickets',description='Configure and manage isolated ticket testing')
        self.bot,self.db=bot,bot.db;self.panel_locks={}
    @app_commands.command(name='setup',description='Configure a dedicated test panel and separate category')
    async def setup(self,interaction:discord.Interaction,panel_channel:discord.TextChannel,category:discord.CategoryChannel):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can configure test tickets.',ephemeral=True)
        guild=interaction.guild;cfg=await load_config(self.db,str(guild.id))
        if panel_channel.guild.id!=guild.id or category.guild.id!=guild.id or str(category.id) in live_category_ids(cfg):
            return await interaction.response.send_message('Choose a dedicated test category that is not a live ticket, reopen, or registered move category.',ephemeral=True)
        if str(panel_channel.id) in {str(cfg['channels'].get('general_panel_channel_id')),str(cfg['channels'].get('staff_panel_channel_id'))}:
            return await interaction.response.send_message('Choose a separate panel channel, not a live ticket panel.',ephemeral=True)
        if category.permissions_for(guild.default_role).view_channel:
            return await interaction.response.send_message('The test category must be private to staff, not visible to everyone.',ephemeral=True)
        for existing in category.channels:
            if existing.id == panel_channel.id:continue
            found=await self.db.fetchone('SELECT id FROM tickets WHERE guild_id=? AND channel_id=? AND is_test=1',(str(guild.id),str(existing.id)))
            if not found:return await interaction.response.send_message('Choose an otherwise empty dedicated category; it contains non-test channels.',ephemeral=True)
        await self.db.execute('INSERT INTO test_ticket_settings(guild_id,panel_channel_id,category_id,panel_message_id) VALUES(?,?,?,NULL) ON CONFLICT(guild_id) DO UPDATE SET panel_channel_id=excluded.panel_channel_id,category_id=excluded.category_id,panel_message_id=CASE WHEN test_ticket_settings.panel_channel_id=excluded.panel_channel_id THEN test_ticket_settings.panel_message_id ELSE NULL END',(str(guild.id),str(panel_channel.id),str(category.id)))
        await interaction.response.send_message('Test configuration saved. Use /test-tickets panel to post the labelled panel. Existing tickets are unchanged. Administrators can always view private channels.',ephemeral=True)
    @app_commands.command(name='panel',description='Post or recover the dedicated test panel')
    async def panel(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can post the test panel.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        guild=interaction.guild;gid=str(guild.id)
        async with self.panel_locks.setdefault(gid,asyncio.Lock()):
            settings=await self.db.fetchone('SELECT * FROM test_ticket_settings WHERE guild_id=?',(gid,))
            channel=guild.get_channel(int(settings['panel_channel_id'])) if settings else None
            if not isinstance(channel,discord.TextChannel) or not guild.me:return await interaction.followup.send('Configure an available test panel channel first.',ephemeral=True)
            perms=channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history):return await interaction.followup.send('Bot needs View, Send, Embed and Read History in the test panel channel.',ephemeral=True)
            marker='Isolated test panel · server '+gid
            embed=discord.Embed(title='🧪 TEST TICKET PANEL',description='Staff only. These create real, clearly labelled test channels; no real report or prize is created. Avoid using sensitive information.',color=0x5865f2);embed.set_footer(text=marker)
            try:
                matches=[]
                async for msg in channel.history(limit=None):
                    if msg.author.id==self.bot.user.id and any(e.footer.text==marker for e in msg.embeds):matches.append(msg)
                    if len(matches)>1:return await interaction.followup.send('Multiple test panels found; inspect and remove duplicates manually.',ephemeral=True)
                if matches:
                    msg=matches[0];await msg.edit(embed=embed,view=TestPanelView(self.bot),allowed_mentions=discord.AllowedMentions.none())
                else:msg=await channel.send(embed=embed,view=TestPanelView(self.bot),allowed_mentions=discord.AllowedMentions.none())
                await self.db.execute('UPDATE test_ticket_settings SET panel_message_id=? WHERE guild_id=? AND panel_channel_id=?',(str(msg.id),gid,str(channel.id)))
            except discord.HTTPException:
                return await interaction.followup.send('Panel delivery was not confirmed. Check channel history before retrying.',ephemeral=True)
            await interaction.followup.send(f'Test panel ready in {channel.mention}.',ephemeral=True)
    @app_commands.command(name='jobs',description='Inspect unresolved test channel creation jobs')
    async def jobs(self,interaction:discord.Interaction):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can inspect test jobs.',ephemeral=True)
        rows=await self.db.fetchall("SELECT * FROM test_ticket_jobs WHERE guild_id=? AND state IN ('creating','uncertain') ORDER BY id LIMIT 20",(str(interaction.guild.id),))
        text='\n'.join(f"#{r['id']} · {r['state']} · category {r['category_id']} · channel {r['channel_id'] or 'unknown'} · marker `{r['marker']}`" for r in rows) or 'No unresolved test jobs.'
        await interaction.response.send_message(text[:1900],ephemeral=True)
    @app_commands.command(name='clear-job',description='Clear a manually inspected uncertain test creation')
    async def clear_job(self,interaction:discord.Interaction,job_id:int,confirm_no_channel:bool=False):
        if not await is_manager(interaction,self.db):return await interaction.response.send_message('Only Manager+ can resolve test jobs.',ephemeral=True)
        row=await self.db.fetchone("SELECT * FROM test_ticket_jobs WHERE guild_id=? AND id=? AND state='uncertain'",(str(interaction.guild.id),job_id))
        if not row:return await interaction.response.send_message('Uncertain test job not found.',ephemeral=True)
        if not confirm_no_channel:return await interaction.response.send_message('Inspect the test category and all server channels, including potentially unmarked channels. Delete any channel created by this job, then set confirm_no_channel:true.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:channels=await interaction.guild.fetch_channels()
        except discord.HTTPException:return await interaction.followup.send('Could not verify server channels; job retained.',ephemeral=True)
        if any(getattr(c,'topic',None)==row['marker'] or str(c.id)==str(row['channel_id']) for c in channels):
            return await interaction.followup.send('A matching channel still exists. Inspect and delete it first; job retained.',ephemeral=True)
        changed=await self.db.execute_changed("UPDATE test_ticket_jobs SET state='cleared' WHERE id=? AND guild_id=? AND state='uncertain'",(job_id,str(interaction.guild.id)))
        await interaction.followup.send('Job cleared after manual confirmation.' if changed else 'Job changed; nothing cleared.',ephemeral=True)
