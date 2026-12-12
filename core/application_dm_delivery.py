"""Durable application notification outbox; Discord calls live in the cog."""
from core.database import now_epoch


def _set_summary(c, row, state):
    field = 'decision_dm_state' if row['kind'] in ('accepted', 'denied') else 'applicant_dm_state'
    kinds = ('accepted', 'denied') if field == 'decision_dm_state' else ('submitted', 'information_requested')
    marks = ','.join('?' for _ in kinds)
    c.execute(f"""UPDATE staff_applications SET {field}=? WHERE guild_id=? AND id=? AND ?=(
        SELECT MAX(id) FROM staff_app_dm_outbox WHERE guild_id=? AND application_id=? AND kind IN ({marks}))""",
        (state, row['guild_id'], row['application_id'], row['id'], row['guild_id'], row['application_id'], *kinds))


async def claim(db, guild_id, outbox_id):
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM staff_app_dm_outbox WHERE id=? AND guild_id=? AND state=\'pending\'', (int(outbox_id), str(guild_id))).fetchone()
            if not row:
                c.rollback(); return None
            app = c.execute('SELECT * FROM staff_applications WHERE id=? AND guild_id=?', (row['application_id'], str(guild_id))).fetchone()
            obsolete = not app or str(app['user_id']) != row['user_id']
            if app and row['kind'] == 'information_requested':
                obsolete = obsolete or app['status'] != 'information_requested' or app['information_request'] != row['detail']
            if app and row['kind'] in ('accepted', 'denied'):
                obsolete = obsolete or app['status'] != row['kind']
            if obsolete:
                stamp = now_epoch()
                c.execute("UPDATE staff_app_dm_outbox SET state='resolved',resolution='superseded',updated_at=? WHERE id=?", (stamp, row['id']))
                if app:
                    _set_summary(c, row, 'resolved')
                c.commit(); return None
            stamp = now_epoch()
            c.execute("UPDATE staff_app_dm_outbox SET state='sending',updated_at=? WHERE id=?", (stamp, row['id']))
            _set_summary(c, row, 'sending')
            c.commit(); return dict(row)
        except Exception:
            c.rollback(); raise


async def finish(db, guild_id, outbox_id, state):
    if state not in ('sent', 'failed', 'uncertain'):
        raise ValueError('Invalid result')
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute("SELECT * FROM staff_app_dm_outbox WHERE id=? AND guild_id=? AND state='sending'", (int(outbox_id), str(guild_id))).fetchone()
            if not row:
                c.rollback(); return False
            c.execute('UPDATE staff_app_dm_outbox SET state=?,updated_at=? WHERE id=?', (state, now_epoch(), row['id']))
            _set_summary(c, row, state)
            c.commit(); return True
        except Exception:
            c.rollback(); raise


async def resolve(db, guild_id, outbox_id, actor_id, action, *, confirm_interrupted=False):
    """Retry only definite failures; ambiguous sends need explicit resolution."""
    if action not in ('retry_failed', 'mark_resolved'):
        return False
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM staff_app_dm_outbox WHERE id=? AND guild_id=?', (int(outbox_id), str(guild_id))).fetchone()
            if not row or (action == 'retry_failed' and row['state'] != 'failed') or (action == 'mark_resolved' and (row['state'] not in ('uncertain', 'failed', 'sending') or (row['state'] == 'sending' and not confirm_interrupted))):
                c.rollback(); return False
            new_state = 'pending' if action == 'retry_failed' else 'resolved'
            c.execute('UPDATE staff_app_dm_outbox SET state=?,updated_at=?,resolved_by=?,resolution=? WHERE id=?', (new_state, now_epoch(), str(actor_id), action, row['id']))
            _set_summary(c, row, new_state)
            c.commit(); return True
        except Exception:
            c.rollback(); raise
