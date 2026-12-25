"""Transactional checklist-gated onboarding completion and role-intent helpers."""
import json
from core.database import now_epoch


def checklist_complete(c, guild_id, user_id, role_id):
    """No configured required tasks preserves the legacy completion behaviour."""
    row = c.execute('''SELECT COUNT(*) AS total,
        SUM(CASE WHEN COALESCE(p.completed,0)=1 THEN 1 ELSE 0 END) AS done
        FROM onboarding_checklist_tasks t
        LEFT JOIN onboarding_checklist_progress p
          ON p.task_id=t.id AND p.guild_id=t.guild_id AND p.user_id=?
        WHERE t.guild_id=? AND t.role_id=? AND t.active=1 AND t.required=1''',
        (str(user_id), str(guild_id), str(role_id))).fetchone()
    return int(row['total'] or 0) == int(row['done'] or 0)


def mark_complete_in_transaction(c, guild_id, user_id):
    """Commit completed status and completion-role intents only after requirements pass."""
    gid, uid = str(guild_id), str(user_id)
    member = c.execute('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?', (gid, uid)).fetchone()
    if not member or member['status'] not in ('accepted', 'completed') or member['notebook_state'] != 'ready' or member['resources_state'] != 'sent':
        return False
    role = c.execute('SELECT completion_role_ids FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?', (gid, member['role_id'])).fetchone()
    if not role or not checklist_complete(c, gid, uid, member['role_id']):
        return False
    try:
        role_ids = json.loads(role['completion_role_ids'] or '[]')
    except (TypeError, ValueError):
        return False
    if not isinstance(role_ids, list) or len(role_ids) > 25 or any(not str(x).isdigit() for x in role_ids):
        return False
    stamp = now_epoch()
    c.execute("UPDATE staff_onboarding_members SET status='completed',last_error=NULL,updated_at=? WHERE guild_id=? AND user_id=? AND status='accepted'", (stamp, gid, uid))
    for role_id in dict.fromkeys(str(x) for x in role_ids):
        c.execute("""INSERT OR IGNORE INTO staff_onboarding_completion_role_intents
            (guild_id,user_id,onboarding_role_id,completion_role_id,state,updated_at)
            VALUES(?,?,?,?,'pending',?)""", (gid, uid, str(member['role_id']), role_id, stamp))
    if member['status'] != 'completed':
        c.execute("INSERT INTO staff_onboarding_events(guild_id,user_id,role_id,kind,created_at) VALUES(?,?,?,'onboarding_completed',?)", (gid, uid, str(member['role_id']), stamp))
    return True


async def mark_complete(db, guild_id, user_id):
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            changed = mark_complete_in_transaction(c, guild_id, user_id)
            c.commit()
            return changed
        except Exception:
            c.rollback()
            raise


async def set_completion_roles(db, guild_id, role_id, completion_role_ids):
    ids = list(dict.fromkeys(str(x) for x in completion_role_ids))
    if len(ids) > 25 or any(not x.isdigit() for x in ids):
        raise ValueError('Configure between zero and 25 valid role IDs.')
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            changed = c.execute('UPDATE staff_onboarding_roles SET completion_role_ids=? WHERE guild_id=? AND role_id=?', (json.dumps(ids), str(guild_id), str(role_id))).rowcount
            if changed:
                stamp=now_epoch()
                for completion_role_id in ids:
                    c.execute("""INSERT OR IGNORE INTO staff_onboarding_completion_role_intents
                        (guild_id,user_id,onboarding_role_id,completion_role_id,state,updated_at)
                        SELECT guild_id,user_id,role_id,?,'pending',? FROM staff_onboarding_members
                        WHERE guild_id=? AND role_id=? AND status='completed' AND notebook_state='ready' AND resources_state='sent'""",
                        (completion_role_id,stamp,str(guild_id),str(role_id)))
            c.commit()
            return bool(changed)
        except Exception:
            c.rollback()
            raise


async def pending_intents(db, guild_id, *, limit=50):
    rows = await db.fetchall("""SELECT i.* FROM staff_onboarding_completion_role_intents i
        JOIN staff_onboarding_members m ON m.guild_id=i.guild_id AND m.user_id=i.user_id
        WHERE i.guild_id=? AND i.state='pending' AND m.status='completed'
        ORDER BY i.updated_at,i.user_id LIMIT ?""", (str(guild_id), int(limit)))
    return [dict(row) for row in rows]


async def set_intent_state(db, guild_id, user_id, onboarding_role_id, completion_role_id, state, error=None):
    if state not in ('pending', 'applying', 'applied', 'failed', 'uncertain', 'cancelled'):
        raise ValueError('Invalid completion role state.')
    return bool(await db.execute_changed("""UPDATE staff_onboarding_completion_role_intents
        SET state=?,error=?,updated_at=? WHERE guild_id=? AND user_id=? AND onboarding_role_id=? AND completion_role_id=?""",
        (state, str(error)[:300] if error else None, now_epoch(), str(guild_id), str(user_id), str(onboarding_role_id), str(completion_role_id))))


async def resolve_intent(db, guild_id, user_id, onboarding_role_id, completion_role_id, actor_id, action):
    if action not in ('retry_failed', 'mark_applied', 'mark_resolved'):
        return False
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM staff_onboarding_completion_role_intents WHERE guild_id=? AND user_id=? AND onboarding_role_id=? AND completion_role_id=?',
                            (str(guild_id), str(user_id), str(onboarding_role_id), str(completion_role_id))).fetchone()
            allowed = {'retry_failed': (('failed',), 'pending'), 'mark_applied': (('uncertain',), 'applied'), 'mark_resolved': (('uncertain', 'failed'), 'resolved')}
            if not row or row['state'] not in allowed[action][0]:
                c.rollback()
                return False
            state = allowed[action][1]
            c.execute('UPDATE staff_onboarding_completion_role_intents SET state=?,error=NULL,updated_at=? WHERE guild_id=? AND user_id=? AND onboarding_role_id=? AND completion_role_id=?',
                      (state, now_epoch(), str(guild_id), str(user_id), str(onboarding_role_id), str(completion_role_id)))
            c.execute("INSERT INTO staff_onboarding_events(guild_id,user_id,actor_id,role_id,kind,created_at,detail) VALUES(?,?,?,?,'completion_role_reconciled',?,?)",
                      (str(guild_id), str(user_id), str(actor_id), str(completion_role_id), now_epoch(), action))
            c.commit()
            return True
        except Exception:
            c.rollback()
            raise
