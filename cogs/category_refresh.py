"""Opt-in managed ticket permission refresh orchestration.

Disabled by default. The executor only scans explicitly enrolled new tickets;
existing channels are not backfilled. Real Discord validation is still needed.
"""
from __future__ import annotations
import asyncio
import io
import json
import logging
import discord
from discord import app_commands
from discord.ext import commands
from core.category_refresh import snapshot, dump
from core.category_refresh_service import CategoryRefresh
from core.config_store import load_config
from core.database import now_epoch
from cogs.tickets import sensitive_manager

log=logging.getLogger('bot.category_refresh')


class CategoryRefreshCog(commands.Cog):
    def __init__(self,bot):
        self.bot,self.db=bot,bot.db
        self.service=CategoryRefresh(bot)
        self.wake=asyncio.Event()
        self.task=None
        self.guild_locks={}

    async def cog_load(self):
        await self.service.pause_interrupted()
        self.wake.set()
        self.task=asyncio.create_task(self.worker())

    async def cog_unload(self):
        if self.task:
            self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass

    @commands.Cog.listener()
    async def on_guild_channel_update(self,before,after):
        if not isinstance(after,discord.CategoryChannel):return
        try:
            if dump(snapshot(before.overwrites))==dump(snapshot(after.overwrites)):return
        except ValueError:
            pass
        tracked=await self.db.fetchone("""SELECT 1 FROM ticket_category_refresh r JOIN ticket_category_refresh_settings s ON s.guild_id=r.guild_id
            WHERE r.guild_id=? AND r.category_id=? AND r.state='ready' AND s.enabled=1 LIMIT 1""",(str(after.guild.id),str(after.id)))
        if tracked:self.wake.set()

    async def reconcile(self):
        if getattr(getattr(self.bot,'runtime',None),'emergency',False):return
        # Explicit registry is the only source of candidates. Reopen/close and
        # claim state are re-read under the per-channel lock in the executor.
        rows=await self.db.fetchall('''SELECT r.ticket_id,r.guild_id FROM ticket_category_refresh r
            JOIN tickets t ON t.id=r.ticket_id AND t.guild_id=r.guild_id
            JOIN ticket_category_refresh_settings s ON s.guild_id=r.guild_id AND s.enabled=1
            WHERE r.state='ready' AND t.status='open' AND (
              (COALESCE(t.reopened_manager_only,0)=0 AND t.ticket_type IN ('general','staff_report')
                AND ((t.staff_id IS NULL AND t.claim_by IS NULL AND t.claim_snapshot IS NULL)
                  OR (t.staff_id IS NOT NULL AND t.claim_by=t.staff_id AND t.claim_snapshot IS NOT NULL)))
              OR (COALESCE(t.reopened_manager_only,0)=0 AND t.ticket_type='winner'
                AND ((t.staff_id IS NULL AND t.claim_by IS NULL) OR (t.staff_id IS NOT NULL AND t.claim_by=t.staff_id)))
              OR (t.reopened_manager_only=1 AND t.claim_snapshot IS NULL
                AND ((t.staff_id IS NULL AND t.claim_by IS NULL) OR (t.staff_id IS NOT NULL AND t.claim_by=t.staff_id)))
            ) ORDER BY r.updated_at,r.ticket_id''')
        for row in rows:
            if getattr(getattr(self.bot,'runtime',None),'emergency',False):break
            guild=self.bot.get_guild(int(row['guild_id']))
            if guild is None:continue
            try:
                # Disabling waits for an in-flight refresh in this guild and
                # prevents a stale scan from starting further Discord edits.
                async with self.guild_locks.setdefault(str(guild.id),asyncio.Lock()):
                    enabled=await self.db.fetchone('SELECT enabled FROM ticket_category_refresh_settings WHERE guild_id=?',(str(guild.id),))
                    if enabled and enabled['enabled'] and not getattr(getattr(self.bot,'runtime',None),'emergency',False):
                        await self.service.refresh_ticket(guild,row['ticket_id'])
            except asyncio.CancelledError:raise
            except Exception:log.exception('Ticket %s category refresh failed',row['ticket_id'])
            # Avoid issuing a burst of fetch/edit requests for a large server.
            await asyncio.sleep(0.25)

    async def worker(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                try:await asyncio.wait_for(self.wake.wait(),timeout=300)
                except asyncio.TimeoutError:pass
                self.wake.clear()
                await self.reconcile()
            except asyncio.CancelledError:raise
            except Exception:
                log.exception('Category refresh scan failed')
                await asyncio.sleep(30)


async def is_manager(bot,interaction):
    if not interaction.guild or not isinstance(interaction.user,discord.Member):return False
    return sensitive_manager(interaction.user,await load_config(bot.db,str(interaction.guild.id)))


class CategoryRefreshGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='ticket-refresh',description='Inspect managed category permission refreshes')
        self.bot,self.db=bot,bot.db

    @app_commands.command(name='configure',description='Enable or disable managed category refresh for new tickets')
    @app_commands.describe(enabled='Enable automatic permission refresh',confirm_review='Confirm you reviewed permissions and tested this in a private server')
    async def configure(self,interaction:discord.Interaction,enabled:bool,confirm_review:bool=False):
        if not await is_manager(self.bot,interaction):return await interaction.response.send_message('Only Manager+ and administrators can configure permission refresh.',ephemeral=True)
        if enabled and not confirm_review:
            return await interaction.response.send_message('First test category changes and permission recovery in a private server. This affects only tickets enrolled when created; old channels are never automatically enrolled. Discord cannot provide a compare-and-swap guarantee. Set confirm_review to true to enable.',ephemeral=True)
        cog=self.bot.get_cog('CategoryRefreshCog')
        if cog is None:return await interaction.response.send_message('Permission refresh is unavailable.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        gid=str(interaction.guild.id);actor=str(interaction.user.id);stamp=now_epoch()
        async with cog.guild_locks.setdefault(gid,asyncio.Lock()):
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute("""INSERT INTO ticket_category_refresh_settings(guild_id,enabled,updated_at,updated_by) VALUES(?,?,?,?)
                        ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled,updated_at=excluded.updated_at,updated_by=excluded.updated_by""",(gid,int(enabled),stamp,actor))
                    c.execute('INSERT INTO ticket_category_refresh_setting_audit(guild_id,actor_id,enabled,occurred_at) VALUES(?,?,?,?)',(gid,actor,int(enabled),stamp))
                    c.commit()
                except Exception:c.rollback();raise
        if enabled:cog.wake.set()
        msg=('Enabled for explicitly enrolled new tickets. Existing channels are not enrolled. Check /ticket-refresh status for paused tickets.' if enabled else
             'Disabled. In-flight refreshes have finished; no new automatic refreshes will begin until enabled again. Existing ticket permissions were not changed by this command.')
        await interaction.followup.send(msg,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='status',description='Inspect a ticket permission refresh and its pending evidence')
    async def status(self,interaction:discord.Interaction,ticket_id:int):
        if not await is_manager(self.bot,interaction):return await interaction.response.send_message('Only Manager+ and administrators can inspect permission refreshes.',ephemeral=True)
        row=await self.db.fetchone('''SELECT r.*,t.status AS ticket_status,t.ticket_type,t.staff_id
            FROM ticket_category_refresh r JOIN tickets t ON t.id=r.ticket_id AND t.guild_id=r.guild_id
            WHERE r.guild_id=? AND r.ticket_id=?''',(str(interaction.guild.id),ticket_id))
        if not row:return await interaction.response.send_message('This ticket is not enrolled. Existing channels are never enrolled automatically.',ephemeral=True)
        evidence={key:row[key] for key in ('ticket_id','guild_id','channel_id','category_id','ticket_status','ticket_type','staff_id','state','last_error','baseline','pending_baseline','pending_before','pending_after','pending_staff_id','pending_claim_before','pending_claim_snapshot')}
        setting=await self.db.fetchone('SELECT enabled FROM ticket_category_refresh_settings WHERE guild_id=?',(str(interaction.guild.id),))
        evidence['automatic_enabled']=bool(setting and setting['enabled'])
        data=json.dumps(evidence,ensure_ascii=True,indent=2).encode('utf-8')
        message=(f"Ticket #{ticket_id} · automatic refresh {'enabled' if evidence['automatic_enabled'] else 'disabled'} · refresh state: {row['state']} · ticket: {row['ticket_status']} · "
                 f"channel <#{row['channel_id']}> · category `{row['category_id']}`.\n"
                 f"Issue: {row['last_error'] or 'none'}\n"
                 'Inspect Discord permissions and the attached snapshots. Use adopt for an unclaimed ticket or resolve-claim for a pending claimed refresh. Neither command edits Discord permissions.')
        await interaction.response.send_message(message[:1900],file=discord.File(io.BytesIO(data),filename=f'ticket-refresh-{ticket_id}.json'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='adopt',description='After review, adopt current category baseline without changing channel')
    @app_commands.describe(ticket_id='Managed ticket ID',confirm_review='Confirm you inspected channel and category permissions and accept that missed changes are not replayed')
    async def adopt(self,interaction:discord.Interaction,ticket_id:int,confirm_review:bool=False):
        if not await is_manager(self.bot,interaction):return await interaction.response.send_message('Only Manager+ and administrators can resolve refreshes.',ephemeral=True)
        if not confirm_review:return await interaction.response.send_message('Inspect /ticket-refresh status and the Discord permissions first. Then set confirm_review to true. This adopts the current category baseline without changing the channel or replaying missed updates.',ephemeral=True)
        cog=self.bot.get_cog('CategoryRefreshCog')
        if cog is None:return await interaction.response.send_message('Permission refresh is unavailable.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        outcome=await cog.service.adopt_after_review(interaction.guild,ticket_id,interaction.user.id)
        if outcome=='adopted':cog.wake.set()
        messages={
            'adopted':'Baseline adopted and audited. Channel permissions were not changed; missed changes were not replayed.',
            'not-enrolled':'This ticket is not enrolled; no channel was changed.',
            'not-paused':'This ticket is not paused; no changes were made.',
            'mismatch':'Channel/category identity or privacy could not be verified. No changes were made.',
            'unsupported':'This ticket is closed, has an unsupported claim or has claim-related pending evidence. Manual review remains required.',
            'changed':'The ticket or permissions changed during review; no changes were made.',
            'unavailable':'Cannot verify current Discord permissions. No changes were made.',
        }
        await interaction.followup.send(messages.get(outcome,'No changes were made; ask an administrator to inspect the logs.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name='resolve-claim',description='Resolve a paused claimed-ticket permission refresh after inspection')
    @app_commands.describe(ticket_id='Managed ticket ID',confirm_review='Confirm you inspected the channel, claim and the pending snapshots')
    async def resolve_claim(self,interaction:discord.Interaction,ticket_id:int,confirm_review:bool=False):
        if not await is_manager(self.bot,interaction):return await interaction.response.send_message('Only Manager+ and administrators can resolve refreshes.',ephemeral=True)
        if not confirm_review:return await interaction.response.send_message('Inspect /ticket-refresh status, the actual Discord channel and its claimant first. Then set confirm_review to true. Nothing is edited in Discord.',ephemeral=True)
        cog=self.bot.get_cog('CategoryRefreshCog')
        if cog is None:return await interaction.response.send_message('Permission refresh is unavailable.',ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        outcome=await cog.service.resolve_claim_after_review(interaction.guild,ticket_id,interaction.user.id)
        if outcome in ('applied','not-applied'):cog.wake.set()
        messages={
            'applied':'The channel matches the intended after-state. Its category and claim baselines were committed together and audited; Discord permissions were not edited.',
            'not-applied':'The channel matches the prior state. The old baselines were retained and the decision was audited; Discord permissions were not edited. A later refresh may retry.',
            'not-enrolled':'This ticket is not enrolled; nothing was changed.',
            'not-paused':'This ticket is not paused; nothing was changed.',
            'unsupported':'The claim, staff inventory or pending evidence cannot be safely verified. Keep the ticket paused and investigate manually.',
            'mismatch':'The channel matches neither verified state or its privacy cannot be verified. Keep it paused and investigate manually.',
            'changed':'State changed during inspection. Nothing was changed; inspect again.',
            'unavailable':'Cannot verify the current Discord state or staff inventory; nothing was changed.',
        }
        await interaction.followup.send(messages.get(outcome,'Nothing was changed; ask an administrator to inspect the logs.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
