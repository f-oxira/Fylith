"""Conservative managed refresh executor (opt-in; disabled by default).

Only explicitly enrolled tickets are considered. General, verified-private
reports, verified winners and Manager-only recreations have distinct policies.
A durable intent precedes each API edit; an interrupted or
ambiguous edit is paused for human review, never blindly replayed.

Discord has no overwrite compare-and-swap. Fetch/recheck reduces, but cannot
eliminate, races with an external administrator or a second bot instance.
"""
from __future__ import annotations
import asyncio
import json
import logging
import discord
from core.category_refresh import snapshot, dump, merge, keep_targets, decode, plan_claimed_ticket
from core.category_claim_policy import scope_for_ticket
from core.category_refresh_privacy import private_report_map
from core.category_winner_privacy import winner_changes_safe
from core.ticket_permissions import category_ticket_overwrites
from core.database import now_epoch

log = logging.getLogger('bot.category_refresh')


class CategoryRefresh:
    def __init__(self, bot):
        self.bot, self.db = bot, bot.db

    async def pause(self, ticket_id, reason):
        await self.db.execute_changed("UPDATE ticket_category_refresh SET state='paused',last_error=?,updated_at=? WHERE ticket_id=? AND state IN ('ready','applying')", (reason[:500], now_epoch(), ticket_id))

    async def pause_interrupted(self):
        # Never infer success or retry: the process could have died at any
        # point on either side of Discord accepting the edit.
        await self.db.execute_changed("UPDATE ticket_category_refresh SET state='paused',last_error='Interrupted permission edit; inspect channel and pending snapshots',updated_at=? WHERE state='applying'", (now_epoch(),))

    async def refresh_ticket(self, guild, ticket_id):
        row = await self.db.fetchone('SELECT channel_id FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?', (ticket_id, str(guild.id)))
        if not row:
            return 'not-enrolled'
        cog = self.bot.get_cog('Tickets')
        if cog is None:
            return 'unavailable'
        async with cog._close_locks.setdefault(int(row['channel_id']), asyncio.Lock()):
            return await self._refresh_locked(guild, ticket_id, row['channel_id'])

    async def _winner_context(self,guild,row,cfg):
        from core.checks import winner_high_roles
        high={str(role.id) for role in winner_high_roles(guild,cfg)}
        if row['is_test']:
            record=await self.db.fetchone('SELECT host_id FROM test_ticket_metadata WHERE ticket_id=? AND channel_id=?',(row['ticket_id'],row['channel_id']))
            host=record['host_id'] if record else None
        else:
            jobs=await self.db.fetchall("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",
                (row['channel_id'],row['creator_id'],str(guild.id)))
            host=jobs[0]['host_id'] if len(jobs)==1 else None
        if not host or not str(host).isdigit():raise ValueError('Winner host mapping is not verifiable')
        return str(host),high

    async def _refresh_locked(self, guild, ticket_id, locked_channel):
        row = await self.db.fetchone('''SELECT r.*,t.status,t.ticket_type,t.creator_id,t.staff_id,t.claim_by,t.claim_snapshot,t.is_test,
            t.reopened_manager_only,t.channel_id AS actual_channel,t.category_id AS actual_category
            FROM ticket_category_refresh r JOIN tickets t ON t.id=r.ticket_id AND t.guild_id=r.guild_id
            WHERE r.ticket_id=? AND r.guild_id=?''', (ticket_id, str(guild.id)))
        if not row or row['state'] != 'ready':
            return 'not-ready'
        if row['channel_id'] != locked_channel or row['actual_channel'] != locked_channel:
            await self.pause(ticket_id, 'Ticket channel changed; inspect the registry')
            return 'paused'
        manager_only=bool(row['reopened_manager_only'])
        winner=row['ticket_type']=='winner' and not manager_only
        if row['status'] != 'open' or (not manager_only and row['ticket_type'] not in ('general','staff_report','winner')):
            return 'deferred'
        claimed=bool(row['staff_id']) and not manager_only and not winner
        if winner:
            # Winner claims do not restore snapshots on unclaim; preserve their
            # existing state and require a verified giveaway/test mapping.
            if (row['staff_id'] and row['claim_by']!=row['staff_id']) or (not row['staff_id'] and row['claim_by']):return 'deferred'
        elif manager_only:
            # Manager-only claims deliberately do not change permissions.
            if row['claim_snapshot'] or (row['staff_id'] and row['claim_by']!=row['staff_id']) or (not row['staff_id'] and row['claim_by']):return 'deferred'
        elif claimed:
            if row['claim_by']!=row['staff_id'] or not row['claim_snapshot']:return 'deferred'
        elif row['claim_by'] or row['claim_snapshot']:
            return 'deferred'
        if row['actual_category'] != row['category_id']:
            await self.pause(ticket_id, 'Ticket category changed outside managed move; inspect before resuming')
            return 'paused'
        if guild.me is None:
            return 'unavailable'
        report = manager_only or row['ticket_type']=='staff_report'
        # A Manager-only recreation must never grant its original opener access.
        privacy_creator=guild.owner_id if manager_only else row['creator_id']
        managers=[]
        if report or claimed or winner:
            try:
                if not guild.chunked:await guild.chunk(cache=True)
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return 'unavailable'
            if not guild.chunked:return 'unavailable'
            from core.config_store import load_config
            from cogs.tickets import sensitive_manager_roles
            cfg=await load_config(self.db,str(guild.id))
            if report:managers=sensitive_manager_roles(guild,cfg)
            if winner:
                try:host,high=await self._winner_context(guild,row,cfg)
                except (ValueError,KeyError,TypeError):return 'deferred'
        try:
            category = await guild.fetch_channel(int(row['category_id']))
            channel = await guild.fetch_channel(int(row['channel_id']))
        except (discord.HTTPException, asyncio.TimeoutError):
            return 'unavailable'
        if not isinstance(category, discord.CategoryChannel) or not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id or category.guild.id != guild.id:
            await self.pause(ticket_id, 'Category or ticket channel could not be verified')
            return 'paused'
        if str(channel.category_id) != row['category_id']:
            await self.pause(ticket_id, 'Discord category differs from registry')
            return 'paused'
        if channel.permissions_for(guild.default_role).view_channel:
            await self.pause(ticket_id, 'Ticket channel is visible to everyone; inspect its privacy before resuming')
            return 'paused'
        mine=channel.permissions_for(guild.me)
        if not (mine.view_channel and mine.manage_channels):
            return 'unavailable'
        try:
            parent = dump(snapshot(category_ticket_overwrites(guild, category)))
            before = dump(snapshot(channel.overwrites))
            # @everyone, opener, bot and any claimant retain their ticket rules.
            protected = {f'r:{guild.default_role.id}', f'm:{row["creator_id"]}', f'm:{guild.me.id}'}
            if manager_only and row['staff_id']:protected.add(f'm:{row["staff_id"]}')
            if winner:
                protected.add(f'm:{host}')
                if row['staff_id']:protected.add(f'm:{row["staff_id"]}')
            claim_after=None
            if claimed:
                try:
                    protected,restricted=scope_for_ticket(guild,row,cfg,guild.me.id)
                    planned,claim_after=plan_claimed_ticket(row['baseline'],before,parent,protected=protected,
                        claim_snapshot=row['claim_snapshot'],restricted=restricted)
                except (ValueError,KeyError,TypeError):
                    # Legacy claims, new staff or manual edits need a manager's
                    # attention; do not modify or guess their old permissions.
                    return 'deferred'
                after=dump(planned)
                claim_after=json.dumps(claim_after,sort_keys=True,separators=(',',':'))
            else:
                after = dump(keep_targets(merge(row['baseline'], before, parent), before, protected))
            desired = decode(guild, after)
            if winner and not winner_changes_safe(guild,before,after,high_role_ids=high,privileged_member_ids={row['creator_id'],host}):
                await self.pause(ticket_id, 'Winner permissions would create unverified low-staff access')
                return 'paused'
            if report and (not private_report_map(guild,before,creator_id=privacy_creator,manager_roles=managers)
                           or not private_report_map(guild,after,creator_id=privacy_creator,manager_roles=managers)):
                await self.pause(ticket_id, 'Report privacy cannot be verified for current or proposed permissions')
                return 'paused'
        except ValueError as exc:
            await self.pause(ticket_id, f'Cannot safely compute refresh: {exc}')
            return 'paused'
        if parent == row['baseline']:
            return 'unchanged'
        # Write intent before any Discord mutation. Keep all snapshots for
        # diagnosis, even if a request times out or its response is lost.
        changed = await self.db.execute_changed("""UPDATE ticket_category_refresh SET state='applying',pending_baseline=?,pending_before=?,pending_after=?,
            pending_staff_id=?,pending_claim_before=?,pending_claim_snapshot=?,updated_at=?,last_error=NULL
            WHERE ticket_id=? AND state='ready' AND baseline=? AND channel_id=? AND category_id=?""",
            (parent, before, after, row['staff_id'] if claimed else None,row['claim_snapshot'] if claimed else None,claim_after,
             now_epoch(), ticket_id, row['baseline'], locked_channel, row['category_id']))
        if changed != 1:
            return 'not-ready'
        try:
            # Check both sources again from Discord, not only gateway cache.
            cat_check = await guild.fetch_channel(int(row['category_id']))
            chan_check = await guild.fetch_channel(int(row['channel_id']))
            if (not isinstance(cat_check, discord.CategoryChannel) or not isinstance(chan_check, discord.TextChannel)
                or str(chan_check.category_id) != row['category_id']
                or chan_check.permissions_for(guild.default_role).view_channel
                or not chan_check.permissions_for(guild.me).manage_channels
                or not chan_check.permissions_for(guild.me).view_channel
                or dump(snapshot(category_ticket_overwrites(guild, cat_check))) != parent
                or dump(snapshot(chan_check.overwrites)) != before):
                await self.pause(ticket_id, 'Category or channel changed before edit; inspect pending snapshots')
                return 'paused'
            ticket_check=await self.db.fetchone('SELECT status,channel_id,category_id,ticket_type,creator_id,is_test,staff_id,claim_by,claim_snapshot,reopened_manager_only FROM tickets WHERE id=? AND guild_id=?',(ticket_id,str(guild.id)))
            if (not ticket_check or ticket_check['status']!='open' or ticket_check['channel_id']!=locked_channel
                or ticket_check['category_id']!=row['category_id'] or ticket_check['ticket_type']!=row['ticket_type']
                or ticket_check['creator_id']!=row['creator_id'] or ticket_check['is_test']!=row['is_test']
                or ticket_check['staff_id']!=row['staff_id'] or ticket_check['claim_by']!=row['claim_by']
                or ticket_check['claim_snapshot']!=row['claim_snapshot'] or bool(ticket_check['reopened_manager_only'])!=manager_only):
                await self.pause(ticket_id, 'Ticket or claim changed before edit; inspect pending snapshots')
                return 'paused'
            if report or claimed or winner:
                cfg=await load_config(self.db,str(guild.id))
                if claimed:
                    p2,r2=scope_for_ticket(guild,row,cfg,guild.me.id)
                    if p2!=protected or r2!=restricted:
                        await self.pause(ticket_id, 'Staff inventory changed before edit; inspect pending snapshots')
                        return 'paused'
                if winner and ((await self._winner_context(guild,row,cfg))!=(host,high)
                    or not winner_changes_safe(guild,before,after,high_role_ids=high,privileged_member_ids={row['creator_id'],host})):
                    await self.pause(ticket_id, 'Winner policy changed before edit; inspect pending snapshots')
                    return 'paused'
                if report:
                    managers=sensitive_manager_roles(guild,cfg)
                    if (not private_report_map(guild,before,creator_id=privacy_creator,manager_roles=managers)
                        or not private_report_map(guild,after,creator_id=privacy_creator,manager_roles=managers)):
                        await self.pause(ticket_id, 'Report privacy changed before edit; inspect pending snapshots')
                        return 'paused'
            if getattr(getattr(self.bot,'runtime',None),'emergency',False):
                await self.pause(ticket_id, 'Emergency mode interrupted a planned permission refresh; inspect pending snapshots')
                return 'paused'
            if after != before:
                await chan_check.edit(overwrites=desired, reason='Managed ticket category permission refresh')
            verified = await guild.fetch_channel(int(row['channel_id']))
            if (not isinstance(verified, discord.TextChannel) or str(verified.category_id) != row['category_id']
                or dump(snapshot(verified.overwrites)) != after):
                await self.pause(ticket_id, 'Channel after edit does not match intended permissions; inspect pending snapshots')
                return 'paused'
            if report or claimed or winner:
                cfg=await load_config(self.db,str(guild.id))
                if claimed:
                    p2,r2=scope_for_ticket(guild,row,cfg,guild.me.id)
                    if p2!=protected or r2!=restricted:
                        await self.pause(ticket_id, 'Staff inventory changed after edit; inspect channel and pending snapshots immediately')
                        return 'paused'
                if winner and ((await self._winner_context(guild,row,cfg))!=(host,high)
                    or not winner_changes_safe(guild,before,after,high_role_ids=high,privileged_member_ids={row['creator_id'],host})):
                    await self.pause(ticket_id, 'Winner policy changed after edit; inspect channel and pending snapshots immediately')
                    return 'paused'
                if report and not private_report_map(guild,after,creator_id=privacy_creator,manager_roles=sensitive_manager_roles(guild,cfg)):
                    await self.pause(ticket_id, 'Report privacy changed after edit; inspect channel and pending snapshots immediately')
                    return 'paused'
            changed=await self._commit_intent(guild.id,row,parent,before,after,claim_after,claimed)
            if not changed:
                await self.pause(ticket_id, 'Ticket changed while refreshing; inspect pending snapshots')
                return 'paused'
            return 'updated'
        except asyncio.CancelledError:
            # Leave applying for startup to pause; never make an assumption.
            raise
        except Exception:
            log.exception('Unconfirmed category refresh for ticket %s', ticket_id)
            await self.pause(ticket_id, 'Permission edit or verification unconfirmed; inspect pending snapshots')
            return 'paused'

    async def _commit_intent(self,guild_id,row,parent,before,after,claim_after,claimed):
        """Commit the new category and claim baselines in one transaction."""
        async with self.db._lock:
            c=self.db._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                reg=c.execute('SELECT * FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',(row['ticket_id'],str(guild_id))).fetchone()
                ticket=c.execute('SELECT * FROM tickets WHERE id=? AND guild_id=?',(row['ticket_id'],str(guild_id))).fetchone()
                if (not reg or not ticket or reg['state']!='applying' or reg['channel_id']!=row['channel_id']
                    or reg['category_id']!=row['category_id'] or reg['baseline']!=row['baseline']
                    or reg['pending_baseline']!=parent or reg['pending_before']!=before or reg['pending_after']!=after
                    or reg['pending_staff_id']!=(row['staff_id'] if claimed else None) or reg['pending_claim_before']!=(row['claim_snapshot'] if claimed else None)
                    or reg['pending_claim_snapshot']!=claim_after or ticket['status']!='open'
                    or ticket['channel_id']!=row['channel_id'] or ticket['category_id']!=row['category_id']
                    or ticket['ticket_type']!=row['ticket_type'] or ticket['creator_id']!=row['creator_id'] or ticket['is_test']!=row['is_test']
                    or bool(ticket['reopened_manager_only'])!=bool(row['reopened_manager_only'])
                    or ticket['staff_id']!=row['staff_id'] or ticket['claim_by']!=row['claim_by']
                    or ticket['claim_snapshot']!=row['claim_snapshot']):
                    c.rollback();return False
                if claimed:
                    changed=c.execute('UPDATE tickets SET claim_snapshot=? WHERE id=? AND guild_id=? AND staff_id=? AND claim_by=? AND claim_snapshot=?',
                        (claim_after,row['ticket_id'],str(guild_id),row['staff_id'],row['claim_by'],row['claim_snapshot'])).rowcount
                    if changed!=1:c.rollback();return False
                c.execute("""UPDATE ticket_category_refresh SET baseline=pending_baseline,state='ready',pending_baseline=NULL,pending_before=NULL,
                    pending_after=NULL,pending_claim_snapshot=NULL,pending_staff_id=NULL,pending_claim_before=NULL,last_error=NULL,updated_at=?
                    WHERE ticket_id=? AND guild_id=? AND state='applying'""",(now_epoch(),row['ticket_id'],str(guild_id)))
                c.commit();return True
            except Exception:
                c.rollback();raise

    async def adopt_after_review(self, guild, ticket_id, actor_id):
        """Adopt the present parent baseline without editing Discord.

        This is a manager's explicit, audited recovery after manually inspecting
        the ticket. It deliberately does not replay missed changes. Normal
        claimed tickets require the separate exact-state recovery method.
        """
        row=await self.db.fetchone('SELECT channel_id FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',(ticket_id,str(guild.id)))
        if not row:return 'not-enrolled'
        cog=self.bot.get_cog('Tickets')
        if cog is None or guild.me is None:return 'unavailable'
        async with cog._close_locks.setdefault(int(row['channel_id']),asyncio.Lock()):
            current=await self.db.fetchone('''SELECT r.*,t.status,t.ticket_type,t.creator_id,t.is_test,t.staff_id,t.claim_by,t.claim_snapshot,
                t.reopened_manager_only,t.channel_id AS actual_channel,t.category_id AS actual_category
                FROM ticket_category_refresh r JOIN tickets t ON t.id=r.ticket_id AND t.guild_id=r.guild_id
                WHERE r.ticket_id=? AND r.guild_id=?''',(ticket_id,str(guild.id)))
            if not current or current['state']!='paused':return 'not-paused'
            if (current['channel_id']!=row['channel_id'] or current['actual_channel']!=current['channel_id']
                or current['actual_category']!=current['category_id']):return 'mismatch'
            manager_only=bool(current['reopened_manager_only'])
            winner=current['ticket_type']=='winner' and not manager_only
            if (current['status']!='open' or (not manager_only and current['ticket_type'] not in ('general','staff_report','winner'))
                or current['pending_staff_id'] or current['pending_claim_before'] or current['pending_claim_snapshot']):return 'unsupported'
            if manager_only or winner:
                if (manager_only and current['claim_snapshot']) or (current['staff_id'] and current['claim_by']!=current['staff_id']) or (not current['staff_id'] and current['claim_by']):return 'unsupported'
            elif current['staff_id'] or current['claim_by'] or current['claim_snapshot']:return 'unsupported'
            report=manager_only or current['ticket_type']=='staff_report'
            privacy_creator=guild.owner_id if manager_only else current['creator_id']
            if report or winner:
                try:
                    if not guild.chunked:await guild.chunk(cache=True)
                except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return 'unavailable'
                if not guild.chunked:return 'unavailable'
                from core.config_store import load_config
                from cogs.tickets import sensitive_manager_roles
            try:
                category=await guild.fetch_channel(int(current['category_id']))
                channel=await guild.fetch_channel(int(current['channel_id']))
                if (not isinstance(category,discord.CategoryChannel) or not isinstance(channel,discord.TextChannel)
                    or category.guild.id!=guild.id or channel.guild.id!=guild.id
                    or str(channel.category_id)!=current['category_id']
                    or channel.permissions_for(guild.default_role).view_channel):return 'mismatch'
                mine=channel.permissions_for(guild.me)
                if not (mine.view_channel and mine.manage_channels):return 'unavailable'
                parent=dump(snapshot(category_ticket_overwrites(guild,category)))
                observed=dump(snapshot(channel.overwrites))
                # Check that all role targets can still be resolved and that
                # the overwrite count remains within Discord's limits.
                decode(guild,parent);decode(guild,observed)
                if report or winner:
                    cfg=await load_config(self.db,str(guild.id))
                    if report and not private_report_map(guild,observed,creator_id=privacy_creator,manager_roles=sensitive_manager_roles(guild,cfg)):return 'mismatch'
                    if winner:
                        host,high=await self._winner_context(guild,current,cfg)
                        if not winner_changes_safe(guild,observed,observed,high_role_ids=high,privileged_member_ids={current['creator_id'],host},strict=True):return 'mismatch'
                category2=await guild.fetch_channel(int(current['category_id']))
                channel2=await guild.fetch_channel(int(current['channel_id']))
                if (not isinstance(category2,discord.CategoryChannel) or not isinstance(channel2,discord.TextChannel)
                    or str(channel2.category_id)!=current['category_id'] or channel2.permissions_for(guild.default_role).view_channel
                    or not channel2.permissions_for(guild.me).view_channel or not channel2.permissions_for(guild.me).manage_channels
                    or dump(snapshot(category_ticket_overwrites(guild,category2)))!=parent
                    or dump(snapshot(channel2.overwrites))!=observed):return 'changed'
                if report or winner:
                    cfg=await load_config(self.db,str(guild.id))
                    if report and not private_report_map(guild,observed,creator_id=privacy_creator,manager_roles=sensitive_manager_roles(guild,cfg)):return 'mismatch'
                    if winner and ((await self._winner_context(guild,current,cfg))!=(host,high)
                        or not winner_changes_safe(guild,observed,observed,high_role_ids=high,privileged_member_ids={current['creator_id'],host},strict=True)):return 'mismatch'
            except (ValueError,KeyError,TypeError,discord.HTTPException,discord.ClientException,asyncio.TimeoutError):return 'unavailable'
            # Retain the pending evidence and manager identity atomically with
            # the new baseline. The ticket lock prevents bot-side claim/move
            # operations; SQL conditions catch out-of-band database changes.
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    fresh=c.execute('SELECT * FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',(ticket_id,str(guild.id))).fetchone()
                    if not fresh or any(fresh[k]!=current[k] for k in ('state','channel_id','category_id','baseline','pending_baseline','pending_before','pending_after','pending_claim_snapshot','pending_staff_id','pending_claim_before')):
                        c.rollback();return 'changed'
                    changed=c.execute("""UPDATE ticket_category_refresh SET baseline=?,state='ready',pending_baseline=NULL,pending_before=NULL,pending_after=NULL,
                        pending_claim_snapshot=NULL,pending_staff_id=NULL,pending_claim_before=NULL,last_error=NULL,updated_at=?
                        WHERE ticket_id=? AND guild_id=? AND state='paused' AND EXISTS
                        (SELECT 1 FROM tickets t WHERE t.id=ticket_category_refresh.ticket_id AND t.guild_id=? AND t.channel_id=? AND t.category_id=?
                        AND t.status='open' AND t.ticket_type=? AND t.creator_id=? AND t.is_test=? AND t.staff_id IS ? AND t.claim_by IS ?
                        AND t.claim_snapshot IS ? AND COALESCE(t.reopened_manager_only,0)=?)""",
                        (parent,now_epoch(),ticket_id,str(guild.id),str(guild.id),current['channel_id'],current['category_id'],current['ticket_type'],
                         current['creator_id'],current['is_test'],current['staff_id'],current['claim_by'],current['claim_snapshot'],int(manager_only))).rowcount
                    if changed!=1:c.rollback();return 'changed'
                    c.execute('''INSERT INTO ticket_category_refresh_audit(ticket_id,guild_id,actor_id,action,occurred_at,old_state,old_error,
                        old_baseline,pending_baseline,pending_before,pending_after,observed_category,observed_channel)
                        VALUES(?,?,?,'adopt-after-review',?,?,?,?,?,?,?,?,?)''',
                        (ticket_id,str(guild.id),str(actor_id),now_epoch(),fresh['state'],fresh['last_error'],fresh['baseline'],
                         fresh['pending_baseline'],fresh['pending_before'],fresh['pending_after'],parent,observed))
                    c.commit();return 'adopted'
                except Exception:
                    c.rollback();raise

    async def resolve_claim_after_review(self,guild,ticket_id,actor_id):
        """Reconcile a paused claim intent by exact snapshots, without an API edit.

        The matching before/after permission map selects which claim snapshot
        and category baseline belong together. Any third state, changed staff
        inventory, changed claim, unverifiable report privacy or ambiguous data
        remains paused. The manager must inspect Discord before invoking this.
        """
        head=await self.db.fetchone('SELECT channel_id FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',(ticket_id,str(guild.id)))
        if not head:return 'not-enrolled'
        cog=self.bot.get_cog('Tickets')
        if not cog or guild.me is None:return 'unavailable'
        async with cog._close_locks.setdefault(int(head['channel_id']),asyncio.Lock()):
            row=await self.db.fetchone('''SELECT r.*,t.status,t.ticket_type,t.creator_id,t.staff_id,t.claim_by,t.claim_snapshot,
                t.reopened_manager_only,t.channel_id AS actual_channel,t.category_id AS actual_category
                FROM ticket_category_refresh r JOIN tickets t ON t.id=r.ticket_id AND t.guild_id=r.guild_id
                WHERE r.ticket_id=? AND r.guild_id=?''',(ticket_id,str(guild.id)))
            if not row or row['state']!='paused':return 'not-paused'
            if (row['actual_channel']!=head['channel_id'] or row['channel_id']!=head['channel_id']
                or row['actual_category']!=row['category_id'] or row['status']!='open'
                or row['ticket_type'] not in ('general','staff_report') or row['reopened_manager_only']
                or not row['staff_id'] or row['claim_by']!=row['staff_id'] or row['pending_staff_id']!=row['staff_id']
                or row['claim_snapshot']!=row['pending_claim_before']
                or not all(row[k] is not None for k in ('pending_baseline','pending_before','pending_after','pending_claim_before','pending_claim_snapshot'))):return 'unsupported'
            try:
                if not guild.chunked:await guild.chunk(cache=True)
                if not guild.chunked:return 'unavailable'
                from core.config_store import load_config
                from cogs.tickets import sensitive_manager_roles
                cfg=await load_config(self.db,str(guild.id))
                protected,restricted=scope_for_ticket(guild,row,cfg,guild.me.id)
                planned,claim_after=plan_claimed_ticket(row['baseline'],row['pending_before'],row['pending_baseline'],
                    protected=protected,claim_snapshot=row['pending_claim_before'],restricted=restricted)
                if (dump(planned)!=dump(row['pending_after'])
                    or claim_after!=json.loads(row['pending_claim_snapshot'])):return 'unsupported'
                category=await guild.fetch_channel(int(row['category_id']))
                channel=await guild.fetch_channel(int(row['channel_id']))
                if (not isinstance(category,discord.CategoryChannel) or not isinstance(channel,discord.TextChannel)
                    or category.guild.id!=guild.id or channel.guild.id!=guild.id or str(channel.category_id)!=row['category_id']
                    or channel.permissions_for(guild.default_role).view_channel
                    or not channel.permissions_for(guild.me).view_channel or not channel.permissions_for(guild.me).manage_channels):return 'mismatch'
                parent=dump(snapshot(category_ticket_overwrites(guild,category)))
                observed=dump(snapshot(channel.overwrites))
                before=dump(row['pending_before']);after=dump(row['pending_after'])
                if observed not in (before,after):return 'mismatch'
                if row['ticket_type']=='staff_report' and not private_report_map(guild,observed,creator_id=row['creator_id'],manager_roles=sensitive_manager_roles(guild,cfg)):
                    return 'mismatch'
                cat2=await guild.fetch_channel(int(row['category_id']))
                ch2=await guild.fetch_channel(int(row['channel_id']))
                if (not isinstance(cat2,discord.CategoryChannel) or not isinstance(ch2,discord.TextChannel)
                    or str(ch2.category_id)!=row['category_id'] or ch2.permissions_for(guild.default_role).view_channel
                    or not ch2.permissions_for(guild.me).view_channel or not ch2.permissions_for(guild.me).manage_channels
                    or dump(snapshot(category_ticket_overwrites(guild,cat2)))!=parent
                    or dump(snapshot(ch2.overwrites))!=observed):return 'changed'
                cfg=await load_config(self.db,str(guild.id))
                if scope_for_ticket(guild,row,cfg,guild.me.id)!=(protected,restricted):return 'changed'
                if row['ticket_type']=='staff_report' and not private_report_map(guild,observed,creator_id=row['creator_id'],manager_roles=sensitive_manager_roles(guild,cfg)):return 'mismatch'
            except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError,ValueError,KeyError,TypeError):return 'unavailable'
            applied=observed==after
            new_baseline=row['pending_baseline'] if applied else row['baseline']
            new_claim=row['pending_claim_snapshot'] if applied else row['pending_claim_before']
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    fresh=c.execute('SELECT * FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',(ticket_id,str(guild.id))).fetchone()
                    ticket=c.execute('SELECT * FROM tickets WHERE id=? AND guild_id=?',(ticket_id,str(guild.id))).fetchone()
                    keys=('state','channel_id','category_id','baseline','pending_baseline','pending_before','pending_after','pending_staff_id','pending_claim_before','pending_claim_snapshot')
                    if (not fresh or any(fresh[k]!=row[k] for k in keys) or not ticket or ticket['status']!='open'
                        or ticket['channel_id']!=row['channel_id'] or ticket['category_id']!=row['category_id']
                        or ticket['ticket_type']!=row['ticket_type'] or ticket['reopened_manager_only']
                        or ticket['staff_id']!=row['staff_id'] or ticket['claim_by']!=row['claim_by'] or ticket['claim_snapshot']!=row['pending_claim_before']):
                        c.rollback();return 'changed'
                    c.execute('UPDATE tickets SET claim_snapshot=? WHERE id=? AND guild_id=?',(new_claim,ticket_id,str(guild.id)))
                    c.execute("""UPDATE ticket_category_refresh SET state='ready',baseline=?,pending_baseline=NULL,pending_before=NULL,pending_after=NULL,
                        pending_staff_id=NULL,pending_claim_before=NULL,pending_claim_snapshot=NULL,last_error=NULL,updated_at=? WHERE ticket_id=? AND guild_id=?""",
                        (new_baseline,now_epoch(),ticket_id,str(guild.id)))
                    c.execute('''INSERT INTO ticket_category_refresh_audit(ticket_id,guild_id,actor_id,action,occurred_at,old_state,old_error,old_baseline,
                        pending_baseline,pending_before,pending_after,pending_staff_id,pending_claim_before,pending_claim_after,observed_category,observed_channel)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(ticket_id,str(guild.id),str(actor_id),
                        'claim-confirmed-after' if applied else 'claim-confirmed-before',now_epoch(),fresh['state'],fresh['last_error'],fresh['baseline'],
                        fresh['pending_baseline'],fresh['pending_before'],fresh['pending_after'],fresh['pending_staff_id'],fresh['pending_claim_before'],fresh['pending_claim_snapshot'],parent,observed))
                    c.commit();return 'applied' if applied else 'not-applied'
                except Exception:c.rollback();raise
