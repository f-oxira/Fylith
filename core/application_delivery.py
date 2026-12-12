"""Durable reservations for experimental application message delivery.

These helpers never inspect Discord. Callers must authorize users, validate the
channel, and verify message history before manually resolving a reservation.
"""
import secrets
from core.database import now_epoch


async def reserve_panel(db, guild_id, channel_id, actor_id):
    gid, cid = str(guild_id), str(channel_id)
    marker = 'staff-app-panel:' + secrets.token_hex(16)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            settings = c.execute('SELECT panel_channel_id,panel_message_id FROM staff_app_settings WHERE guild_id=?', (gid,)).fetchone()
            if not settings or settings['panel_message_id'] or (settings['panel_channel_id'] and settings['panel_channel_id'] != cid):
                c.rollback()
                return None
            if c.execute("SELECT 1 FROM staff_app_message_intents WHERE guild_id=? AND kind='panel' AND subject_id='panel' AND state!='missing'", (gid,)).fetchone():
                c.rollback()
                return None
            stamp = now_epoch()
            intent_id = c.execute("""INSERT INTO staff_app_message_intents
                (guild_id,kind,subject_id,destination_id,marker,state,created_at,updated_at,actor_id)
                VALUES(?,'panel','panel',?,?,'sending',?,?,?)""", (gid, cid, marker, stamp, stamp, str(actor_id))).lastrowid
            c.commit()
            return {'id': intent_id, 'marker': marker}
        except Exception:
            c.rollback()
            raise


async def mark_uncertain(db, guild_id, intent_id):
    return bool(await db.execute_changed("UPDATE staff_app_message_intents SET state='uncertain',updated_at=? WHERE id=? AND guild_id=? AND state='sending'", (now_epoch(), int(intent_id), str(guild_id))))


async def record_panel(db, guild_id, intent_id, channel_id, message_id, *, resolver_id=None):
    """Record a known message and set configuration in one transaction.

    A conflicting setting leaves the intent unresolved and stores the message
    ID, so an operator can investigate without accidentally posting again.
    """
    gid, cid, mid = str(guild_id), str(channel_id), str(message_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            intent = c.execute("SELECT * FROM staff_app_message_intents WHERE id=? AND guild_id=? AND kind='panel' AND destination_id=? AND state IN ('sending','uncertain')", (int(intent_id), gid, cid)).fetchone()
            if not intent or (intent['message_id'] and intent['message_id'] != mid):
                c.rollback()
                return False
            settings = c.execute('SELECT panel_channel_id,panel_message_id FROM staff_app_settings WHERE guild_id=?', (gid,)).fetchone()
            if not settings or (settings['panel_channel_id'] and settings['panel_channel_id'] != cid) or (settings['panel_message_id'] and settings['panel_message_id'] != mid):
                c.execute("UPDATE staff_app_message_intents SET state='uncertain',message_id=?,updated_at=? WHERE id=?", (mid, now_epoch(), intent['id']))
                c.commit()
                return False
            c.execute('UPDATE staff_app_settings SET panel_channel_id=?,panel_message_id=? WHERE guild_id=?', (cid, mid, gid))
            c.execute("UPDATE staff_app_message_intents SET state='sent',message_id=?,updated_at=?,resolved_by=?,resolution=? WHERE id=?", (mid, now_epoch(), str(resolver_id) if resolver_id is not None else None, 'verified' if resolver_id is not None else None, intent['id']))
            c.commit()
            return True
        except Exception:
            c.rollback()
            raise


async def confirm_panel_missing(db, guild_id, intent_id, actor_id):
    """Record an explicitly inspected missing message; caller verifies Discord."""
    return bool(await db.execute_changed("""UPDATE staff_app_message_intents SET state='missing',updated_at=?,resolved_by=?,resolution='manager_confirmed_missing'
        WHERE id=? AND guild_id=? AND kind='panel' AND state IN ('sending','uncertain') AND message_id IS NULL""", (now_epoch(), str(actor_id), int(intent_id), str(guild_id))))
