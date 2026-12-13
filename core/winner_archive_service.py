"""Conservative recovery of an expired winner ticket's archive.

The close transaction stores the exact before/after intent. A retry edits only
when the fetched channel still matches one of those states; it pauses on any
other state. Discord does not support compare-and-swap, so the final check and
write can still race with external edits. One bot process is required.
"""
import asyncio
import logging
import discord
from core.category_refresh import snapshot, dump, decode, get_field
from core.category_winner_privacy import winner_changes_safe
from core.checks import winner_high_roles
from core.config_store import load_config
from core.database import now_epoch

log=logging.getLogger('bot.winner_archive')


class WinnerArchive:
    def __init__(self,bot):self.bot,self.db=bot,bot.db

    async def pause(self,ident,reason):
        await self.db.execute_changed("""UPDATE winner_deadline_archive_jobs SET state='paused',last_error=?,updated_at=?
            WHERE deadline_id=? AND state IN ('pending','applying','archived')""",(reason[:500],now_epoch(),ident))

    async def resume(self,guild,ident):
        """Caller holds the same per-channel lock as ticket close/reopen."""
        row=await self.db.fetchone("""SELECT j.*,d.state AS deadline_state,d.closed_at AS deadline_closed_at,d.winner_id,
            t.status AS ticket_status,t.ticket_type,t.creator_id,t.is_test,t.reopened_manager_only,
            t.channel_id AS ticket_channel,t.closed_at AS actual_closed_at
            FROM winner_deadline_archive_jobs j JOIN winner_ticket_deadlines d ON d.id=j.deadline_id AND d.guild_id=j.guild_id
            JOIN tickets t ON t.id=j.ticket_id AND t.guild_id=j.guild_id
            WHERE j.deadline_id=? AND j.guild_id=?""",(ident,str(guild.id)))
        if not row or row['state'] not in ('pending','applying','archived'):return 'not-ready'
        if (row['ticket_status']!='closed' or row['ticket_type']!='winner' or row['is_test'] or row['reopened_manager_only']
            or row['ticket_channel']!=row['channel_id'] or row['actual_closed_at']!=row['ticket_closed_at']
            or row['creator_id']!=row['winner_id'] or row['deadline_state']!='expired' or row['deadline_closed_at'] is None):
            await self.pause(ident,'Ticket or deadline changed; inspect the channel');return 'paused'
        jobs=await self.db.fetchall("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
            WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(row['channel_id'],row['winner_id'],str(guild.id)))
        if len(jobs)!=1 or str(jobs[0]['host_id'])!=row['host_id']:
            await self.pause(ident,'Winner/host mapping changed; inspect the channel');return 'paused'
        if getattr(getattr(self.bot,'runtime',None),'emergency',False):return 'unavailable'
        async def still_current(states):
            current=await self.db.fetchone("""SELECT j.state FROM winner_deadline_archive_jobs j
                JOIN winner_ticket_deadlines d ON d.id=j.deadline_id AND d.guild_id=j.guild_id
                JOIN tickets t ON t.id=j.ticket_id AND t.guild_id=j.guild_id
                WHERE j.deadline_id=? AND j.guild_id=? AND j.channel_id=? AND t.status='closed' AND t.channel_id=j.channel_id
                  AND t.closed_at=j.ticket_closed_at AND t.ticket_type='winner' AND t.is_test=0 AND t.reopened_manager_only=0
                  AND t.creator_id=d.winner_id AND d.state='expired' AND d.closed_at=?""",(ident,str(guild.id),row['channel_id'],row['deadline_closed_at']))
            mapped=await self.db.fetchall("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(row['channel_id'],row['winner_id'],str(guild.id)))
            return bool(current and current['state'] in states and len(mapped)==1 and str(mapped[0]['host_id'])==row['host_id'])
        try:
            if not guild.chunked:await guild.chunk(cache=True)
            if not guild.chunked or not guild.me:return 'unavailable'
            cfg=await load_config(self.db,str(guild.id))
            high={str(role.id) for role in winner_high_roles(guild,cfg)}
            # The winner must be read-only even when they were also the host.
            if get_field(row['after_overwrites'],f"m:{row['winner_id']}",'send_messages') is not False:
                await self.pause(ident,'Winner read-only archive cannot be verified');return 'paused'
            if not winner_changes_safe(guild,row['after_overwrites'],row['after_overwrites'],high_role_ids=high,
                                       privileged_member_ids={row['winner_id'],row['host_id']},strict=True):
                await self.pause(ident,'Proposed winner archive privacy cannot be verified');return 'paused'
            desired=decode(guild,row['after_overwrites'])
            def matches(channel,prefix):
                return (str(channel.category_id) == str(row['category_id']) and channel.name==row[prefix+'_name']
                    and channel.topic==row[prefix+'_topic'] and dump(snapshot(channel.overwrites))==row[prefix+'_overwrites'])
            async def fetch():
                channel=await guild.fetch_channel(int(row['channel_id']))
                if not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id or str(channel.id)!=row['channel_id']:
                    raise ValueError('Channel identity changed')
                return channel
            channel=await fetch()
            perms=channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.manage_channels):return 'unavailable'
            before=matches(channel,'before');after=matches(channel,'after')
            if not before and not after:
                await self.pause(ident,'Channel differs from saved before and after snapshots');return 'paused'
            if row['state']=='archived' and not after:
                await self.pause(ident,'Verified archive changed before posting controls');return 'paused'
            if not after:
                changed=await self.db.execute_changed("UPDATE winner_deadline_archive_jobs SET state='applying',updated_at=? WHERE deadline_id=? AND state IN ('pending','applying')",(now_epoch(),ident))
                if not changed:return 'not-ready'
                channel=await fetch()
                cfg2=await load_config(self.db,str(guild.id));high2={str(r.id) for r in winner_high_roles(guild,cfg2)}
                if (not matches(channel,'before') or high2!=high or not await still_current({'applying'}) or not winner_changes_safe(guild,row['after_overwrites'],row['after_overwrites'],high_role_ids=high2,
                    privileged_member_ids={row['winner_id'],row['host_id']},strict=True)):
                    await self.pause(ident,'Channel or staff policy changed before archive edit');return 'paused'
                if getattr(getattr(self.bot,'runtime',None),'emergency',False):return 'unavailable'
                await channel.edit(name=row['after_name'],topic=row['after_topic'],overwrites=desired,reason='Recover expired winner ticket archive')
                channel=await fetch()
                if not matches(channel,'after'):
                    await self.pause(ident,'Archive did not match the intended state after edit');return 'paused'
            cfg2=await load_config(self.db,str(guild.id));high2={str(r.id) for r in winner_high_roles(guild,cfg2)}
            if high2!=high or not winner_changes_safe(guild,row['after_overwrites'],row['after_overwrites'],high_role_ids=high2,
                    privileged_member_ids={row['winner_id'],row['host_id']},strict=True):
                await self.pause(ident,'Staff policy changed after archive edit');return 'paused'
            changed=await self.db.execute_changed("UPDATE winner_deadline_archive_jobs SET state='archived',last_error=NULL,updated_at=? WHERE deadline_id=? AND state IN ('pending','applying','archived')",(now_epoch(),ident))
            if not changed:return 'not-ready'
            channel=await fetch()
            if not matches(channel,'after') or not await still_current({'archived'}):
                await self.pause(ident,'Archived channel or ticket state changed before controls');return 'paused'
            if getattr(getattr(self.bot,'runtime',None),'emergency',False):return 'unavailable'
            changed=await self.db.execute_changed("UPDATE winner_deadline_archive_jobs SET state='sending_controls',updated_at=? WHERE deadline_id=? AND state='archived'",(now_epoch(),ident))
            if not changed:return 'not-ready'
            from cogs.tickets import ClosedTicketView
            embed=discord.Embed(title=f"🔒 Ticket #{row['ticket_id']} closed",description='Staff can reopen or delete this channel. Transcripts are handled automatically.',color=0x747f8d)
            embed.set_footer(text=f'Winner deadline archive #{ident}')
            try:
                message=await channel.send(embed=embed,view=ClosedTicketView(self.bot),allowed_mentions=discord.AllowedMentions.none())
                verified=await fetch()
                cfg3=await load_config(self.db,str(guild.id));high3={str(r.id) for r in winner_high_roles(guild,cfg3)}
                if (not matches(verified,'after') or high3!=high or not await still_current({'sending_controls'}) or not winner_changes_safe(guild,row['after_overwrites'],row['after_overwrites'],
                    high_role_ids=high3,privileged_member_ids={row['winner_id'],row['host_id']},strict=True)):
                    raise ValueError('Archive privacy changed while posting controls')
            except asyncio.CancelledError:raise
            except Exception:
                await self.db.execute_changed("UPDATE winner_deadline_archive_jobs SET state='controls_uncertain',last_error='Controls delivery unconfirmed; inspect manually',updated_at=? WHERE deadline_id=? AND state='sending_controls'",(now_epoch(),ident))
                return 'uncertain'
            async with self.db._lock:
                c=self.db._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    mapping=c.execute("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                        WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(row['channel_id'],row['winner_id'],str(guild.id))).fetchall()
                    if len(mapping)!=1 or str(mapping[0]['host_id'])!=row['host_id']:raise RuntimeError('Winner mapping changed during archive completion')
                    changed=c.execute("UPDATE winner_deadline_archive_jobs SET state='complete',control_message_id=?,last_error=NULL,updated_at=? WHERE deadline_id=? AND state='sending_controls'",(str(message.id),now_epoch(),ident)).rowcount
                    if changed!=1:raise RuntimeError('Archive job changed during control delivery')
                    changed=c.execute("""UPDATE winner_ticket_deadlines SET last_error=NULL WHERE id=? AND guild_id=? AND state='expired' AND closed_at=?
                        AND EXISTS (SELECT 1 FROM tickets t WHERE t.id=? AND t.guild_id=? AND t.channel_id=? AND t.status='closed' AND t.closed_at=?)""",
                        (ident,str(guild.id),row['deadline_closed_at'],row['ticket_id'],str(guild.id),row['channel_id'],row['ticket_closed_at'])).rowcount
                    if changed!=1:raise RuntimeError('Ticket or deadline changed during archive completion')
                    c.commit()
                except Exception:
                    c.rollback()
                    # The message may exist even if its ID could not be saved.
                    try:
                        c.execute("UPDATE winner_deadline_archive_jobs SET state='controls_uncertain',last_error='Controls delivery or recording unconfirmed; inspect manually',updated_at=? WHERE deadline_id=? AND state='sending_controls'",(now_epoch(),ident));c.commit()
                    except Exception:c.rollback()
                    raise
            return 'complete'
        except asyncio.CancelledError:raise
        except (discord.HTTPException,discord.ClientException,asyncio.TimeoutError):
            # An edit may have succeeded. The next scan compares both exact
            # snapshots before deciding whether it may reapply the same intent.
            await self.db.execute_changed("UPDATE winner_deadline_archive_jobs SET last_error='Discord request unconfirmed; retry will inspect both snapshots',updated_at=? WHERE deadline_id=? AND state IN ('pending','applying','archived')",(now_epoch(),ident))
            return 'unavailable'
        except ValueError as exc:
            await self.pause(ident,f'Archive cannot be verified: {exc}');return 'paused'
