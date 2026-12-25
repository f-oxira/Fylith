"""Transactional application storage and configuration foundation.

Discord-facing code MUST:
- enforce server-side reviewer/manager permissions on every interaction
- validate channel types, guild ownership, role hierarchy, and effective privacy
- avoid leaking application answers to public channels/logs or the wrong user
- reconcile Discord side effects (messages/DMs/role assignment) explicitly

This module performs no Discord calls.
"""
from __future__ import annotations
import json
from core.database import now_epoch

MAX_QUESTIONS = 25
MAX_LABEL = 45
MAX_ANSWER = 4000
MAX_INSTRUCTIONS = 1500
MAX_REASON = 1200
QUESTION_STYLES = ('short', 'paragraph')


def _units(text):
    return len(str(text).encode('utf-16-le')) // 2


def _event(c, gid, app_id, actor, kind, stamp):
    c.execute('INSERT INTO staff_app_events(guild_id,application_id,actor_id,kind,created_at) VALUES(?,?,?,?,?)',
              (gid, int(app_id), str(actor), kind, stamp))


def _clean_role_ids(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return []
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        item = str(item)
        if item.isdigit() and item not in out:
            out.append(item)
    return out[:25]


def _dump_role_ids(value):
    return json.dumps(_clean_role_ids(value))


def _settings_row(row):
    if not row:
        return None
    data = dict(row)
    data['reviewer_role_ids'] = _clean_role_ids(data.get('reviewer_role_ids'))
    data['accepted_role_ids'] = _clean_role_ids(data.get('accepted_role_ids'))
    return data


async def ensure_settings(db, guild_id):
    gid = str(guild_id)
    await db.execute('INSERT OR IGNORE INTO staff_app_settings(guild_id) VALUES(?)', (gid,))
    row = await db.fetchone('SELECT * FROM staff_app_settings WHERE guild_id=?', (gid,))
    return _settings_row(row)


async def get_settings(db, guild_id):
    row = await db.fetchone('SELECT * FROM staff_app_settings WHERE guild_id=?', (str(guild_id),))
    return _settings_row(row)


async def set_settings(db, guild_id, **fields):
    gid = str(guild_id)
    allowed = {'enabled', 'cooldown_seconds', 'reviewer_role_ids', 'accepted_role_ids', 'trigger_onboarding',
               'panel_channel_id', 'review_channel_id', 'accepted_channel_id', 'denied_channel_id',
               'instructions', 'panel_message_id', 'departure_policy'}
    updates = {}
    for key, value in fields.items():
        if key not in allowed:
            raise ValueError(f'Unknown setting: {key}')
        if key in ('enabled', 'trigger_onboarding'):
            updates[key] = int(bool(value))
        elif key == 'cooldown_seconds':
            value = int(value)
            if value < 0 or value > 365 * 86400:
                raise ValueError('Cooldown must be between 0 and 365 days.')
            updates[key] = value
        elif key in ('reviewer_role_ids', 'accepted_role_ids'):
            updates[key] = _dump_role_ids(value)
        elif key == 'instructions':
            value = str(value or '').strip()
            if _units(value) > MAX_INSTRUCTIONS:
                raise ValueError(f'Instructions must be {MAX_INSTRUCTIONS} characters or fewer.')
            updates[key] = value
        elif key == 'departure_policy':
            if value not in ('retain','close_open'):
                raise ValueError('Departure policy must be retain or close_open.')
            updates[key] = value
        else:
            updates[key] = None if value in (None, '') else str(value)
    if not updates:
        return await ensure_settings(db, gid)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            c.execute('INSERT OR IGNORE INTO staff_app_settings(guild_id) VALUES(?)', (gid,))
            sets = ','.join(f'{k}=?' for k in updates)
            c.execute(f'UPDATE staff_app_settings SET {sets} WHERE guild_id=?', (*updates.values(), gid))
            c.commit()
        except Exception:
            c.rollback(); raise
    return await get_settings(db, gid)


async def list_questions(db, guild_id, *, active_only=True):
    gid = str(guild_id)
    if active_only:
        rows = await db.fetchall('SELECT * FROM staff_app_questions WHERE guild_id=? AND active=1 ORDER BY position,id', (gid,))
    else:
        rows = await db.fetchall('SELECT * FROM staff_app_questions WHERE guild_id=? ORDER BY position,id', (gid,))
    return [dict(r) for r in rows]


async def get_question(db, guild_id, question_id):
    row = await db.fetchone('SELECT * FROM staff_app_questions WHERE guild_id=? AND id=?', (str(guild_id), int(question_id)))
    return dict(row) if row else None


def _validate_question(label, required, max_length, style):
    label = str(label or '').strip()
    if not 1 <= _units(label) <= MAX_LABEL:
        raise ValueError(f'Question label must be 1-{MAX_LABEL} characters.')
    style = str(style or 'paragraph').lower()
    if style not in QUESTION_STYLES:
        raise ValueError('Question style must be short or paragraph.')
    try:
        max_length = int(max_length)
    except Exception:
        max_length = 1000
    if not 1 <= max_length <= MAX_ANSWER:
        raise ValueError(f'Max answer length must be 1-{MAX_ANSWER}.')
    return label, int(bool(required)), max_length, style


async def add_question(db, guild_id, label, *, required=True, max_length=1000, style='paragraph', actor_id=None):
    gid = str(guild_id)
    label, required, max_length, style = _validate_question(label, required, max_length, style)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            c.execute('INSERT OR IGNORE INTO staff_app_settings(guild_id) VALUES(?)', (gid,))
            count = c.execute('SELECT COUNT(*) FROM staff_app_questions WHERE guild_id=? AND active=1', (gid,)).fetchone()[0]
            if count >= MAX_QUESTIONS:
                c.rollback(); return None, f'You can configure at most {MAX_QUESTIONS} active questions.'
            pos = (c.execute('SELECT COALESCE(MAX(position),0) FROM staff_app_questions WHERE guild_id=? AND active=1', (gid,)).fetchone()[0] or 0) + 1
            cur = c.execute('INSERT INTO staff_app_questions(guild_id,position,label,required,max_length,style,active) VALUES(?,?,?,?,?,?,1)',
                            (gid, pos, label, required, max_length, style))
            qid = cur.lastrowid
            if actor_id is not None:
                _event(c, gid, 0, actor_id, f'question_added:{qid}', now_epoch())
            c.commit(); return qid, 'Question added.'
        except Exception:
            c.rollback(); raise


async def edit_question(db, guild_id, question_id, *, label=None, required=None, max_length=None, style=None, actor_id=None):
    gid = str(guild_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM staff_app_questions WHERE guild_id=? AND id=? AND active=1', (gid, int(question_id))).fetchone()
            if not row:
                c.rollback(); return False, 'Question not found.'
            new_label = row['label'] if label is None else label
            new_required = row['required'] if required is None else required
            new_max = row['max_length'] if max_length is None else max_length
            new_style = row['style'] if style is None else style
            new_label, new_required, new_max, new_style = _validate_question(new_label, new_required, new_max, new_style)
            c.execute('UPDATE staff_app_questions SET label=?,required=?,max_length=?,style=? WHERE id=? AND guild_id=?',
                      (new_label, new_required, new_max, new_style, int(question_id), gid))
            if actor_id is not None:
                _event(c, gid, 0, actor_id, f'question_edited:{int(question_id)}', now_epoch())
            c.commit(); return True, 'Question updated.'
        except Exception:
            c.rollback(); raise


async def remove_question(db, guild_id, question_id, *, actor_id=None):
    gid = str(guild_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT id FROM staff_app_questions WHERE guild_id=? AND id=? AND active=1', (gid, int(question_id))).fetchone()
            if not row:
                c.rollback(); return False, 'Question not found.'
            c.execute('UPDATE staff_app_questions SET active=0 WHERE id=? AND guild_id=?', (int(question_id), gid))
            # compact positions
            rows = c.execute('SELECT id FROM staff_app_questions WHERE guild_id=? AND active=1 ORDER BY position,id', (gid,)).fetchall()
            for i, r in enumerate(rows, start=1):
                c.execute('UPDATE staff_app_questions SET position=? WHERE id=?', (i, r['id']))
            if actor_id is not None:
                _event(c, gid, 0, actor_id, f'question_removed:{int(question_id)}', now_epoch())
            c.commit(); return True, 'Question removed.'
        except Exception:
            c.rollback(); raise


async def reorder_question(db, guild_id, question_id, new_position, *, actor_id=None):
    gid = str(guild_id)
    new_position = int(new_position)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            rows = c.execute('SELECT id FROM staff_app_questions WHERE guild_id=? AND active=1 ORDER BY position,id', (gid,)).fetchall()
            ids = [r['id'] for r in rows]
            if int(question_id) not in ids:
                c.rollback(); return False, 'Question not found.'
            ids.remove(int(question_id))
            new_position = max(1, min(new_position, len(ids) + 1))
            ids.insert(new_position - 1, int(question_id))
            for i, qid in enumerate(ids, start=1):
                c.execute('UPDATE staff_app_questions SET position=? WHERE id=? AND guild_id=?', (i, qid, gid))
            if actor_id is not None:
                _event(c, gid, 0, actor_id, f'question_reordered:{int(question_id)}:{new_position}', now_epoch())
            c.commit(); return True, 'Question moved.'
        except Exception:
            c.rollback(); raise


async def create_draft(db, guild_id, user_id):
    gid, uid = str(guild_id), str(user_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE'); stamp = now_epoch()
            cfg = c.execute('SELECT * FROM staff_app_settings WHERE guild_id=?', (gid,)).fetchone()
            if not cfg or not cfg['enabled']:
                c.rollback(); return None, 'Applications are closed.'
            if c.execute("SELECT 1 FROM staff_applications WHERE guild_id=? AND user_id=? AND status IN ('draft','pending','information_requested')", (gid, uid)).fetchone():
                c.rollback(); return None, 'An open application already exists.'
            last = c.execute('SELECT MAX(submitted_at) FROM staff_applications WHERE guild_id=? AND user_id=?', (gid, uid)).fetchone()[0]
            cooldown = int(cfg['cooldown_seconds'] or 0)
            if last is not None and cooldown > 0 and stamp - int(last) < cooldown:
                c.rollback(); return None, 'Application cooldown is still active.'
            questions = c.execute('SELECT id,label,required,max_length,style FROM staff_app_questions WHERE guild_id=? AND active=1 ORDER BY position,id', (gid,)).fetchall()
            if not 1 <= len(questions) <= MAX_QUESTIONS:
                c.rollback(); return None, f'Applications are not ready: configure 1–{MAX_QUESTIONS} questions.'
            for q in questions:
                if not 1 <= _units(q['label']) <= MAX_LABEL or not 1 <= int(q['max_length']) <= MAX_ANSWER or q['style'] not in QUESTION_STYLES:
                    c.rollback(); return None, 'Applications are not ready: a question is invalid.'
            aid = c.execute('INSERT INTO staff_applications(guild_id,user_id,questions,created_at,updated_at) VALUES(?,?,?,?,?)',
                            (gid, uid, json.dumps([dict(q) for q in questions]), stamp, stamp)).lastrowid
            _event(c, gid, aid, uid, 'draft_created', stamp); c.commit(); return aid, 'Draft created.'
        except Exception:
            c.rollback(); raise


async def get_application(db, guild_id, application_id):
    row = await db.fetchone('SELECT * FROM staff_applications WHERE guild_id=? AND id=?', (str(guild_id), int(application_id)))
    if not row:
        return None
    data = dict(row)
    for key in ('questions', 'answers'):
        try:
            data[key] = json.loads(data[key]) if data.get(key) else ([] if key == 'questions' else {})
        except Exception:
            data[key] = [] if key == 'questions' else {}
    return data


async def get_draft(db, guild_id, application_id, user_id):
    row = await db.fetchone("SELECT * FROM staff_applications WHERE guild_id=? AND id=? AND user_id=? AND status='draft'",
                           (str(guild_id), int(application_id), str(user_id)))
    if not row:
        return None
    data = dict(row)
    data['questions'] = json.loads(data['questions']) if data['questions'] else []
    data['answers'] = json.loads(data['answers']) if data['answers'] else {}
    return data


async def active_application_for_user(db, guild_id, user_id):
    row = await db.fetchone("""SELECT * FROM staff_applications
        WHERE guild_id=? AND user_id=? AND status IN ('draft','pending','information_requested')
        ORDER BY id DESC LIMIT 1""", (str(guild_id), str(user_id)))
    if not row:
        return None
    data = dict(row)
    data['questions'] = json.loads(data['questions']) if data['questions'] else []
    data['answers'] = json.loads(data['answers']) if data['answers'] else {}
    return data


async def save_answers(db, guild_id, application_id, user_id, answers):
    if not isinstance(answers, dict):
        raise ValueError('Answers must be a mapping.')
    gid, uid = str(guild_id), str(user_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            app = c.execute("SELECT * FROM staff_applications WHERE id=? AND guild_id=? AND user_id=? AND status='draft'", (int(application_id), gid, uid)).fetchone()
            if not app:
                c.rollback(); return False
            questions = {str(q['id']): q for q in json.loads(app['questions'])}
            saved = json.loads(app['answers']) if app['answers'] else {}
            for key, value in answers.items():
                key = str(key)
                if key not in questions or not isinstance(value, str) or _units(value) > int(questions[key]['max_length']):
                    raise ValueError('Invalid question or answer length.')
                saved[key] = value
            stamp = now_epoch()
            c.execute('UPDATE staff_applications SET answers=?,updated_at=? WHERE id=?', (json.dumps(saved, ensure_ascii=False), stamp, app['id']))
            _event(c, gid, app['id'], uid, 'draft_updated', stamp); c.commit(); return True
        except Exception:
            c.rollback(); raise


async def submit(db, guild_id, application_id, user_id):
    gid, uid = str(guild_id), str(user_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            app = c.execute("SELECT * FROM staff_applications WHERE id=? AND guild_id=? AND user_id=? AND status='draft'", (int(application_id), gid, uid)).fetchone()
            cfg = c.execute('SELECT enabled FROM staff_app_settings WHERE guild_id=?', (gid,)).fetchone()
            if not app or not cfg or not cfg['enabled']:
                c.rollback(); return False, 'Application is not open.'
            answers = json.loads(app['answers']) if app['answers'] else {}
            for q in json.loads(app['questions']):
                if q['required'] and not str(answers.get(str(q['id']), '')).strip():
                    c.rollback(); return False, 'Answer every required question.'
            stamp = now_epoch()
            c.execute("UPDATE staff_applications SET status='pending',applicant_dm_state='pending',submitted_at=?,updated_at=? WHERE id=?", (stamp, stamp, app['id']))
            _event(c, gid, app['id'], uid, 'submitted', stamp)
            c.execute("INSERT INTO staff_app_dm_outbox(guild_id,application_id,user_id,kind,created_at,updated_at) VALUES(?,?,?,'submitted',?,?)", (gid, app['id'], uid, stamp, stamp))
            c.commit(); return True, 'Submitted.'
        except Exception:
            c.rollback(); raise


async def request_information(db, guild_id, application_id, reviewer_id, note):
    note = str(note or '').strip()
    if not 1 <= _units(note) <= MAX_REASON:
        raise ValueError(f'An information request of 1–{MAX_REASON} units is required.')
    gid = str(guild_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE'); stamp = now_epoch()
            change = c.execute("UPDATE staff_applications SET status='information_requested',information_request=?,reviewer_id=?,applicant_dm_state='pending',updated_at=? WHERE guild_id=? AND id=? AND status='pending'",
                               (note, str(reviewer_id), stamp, gid, int(application_id))).rowcount
            if change:
                _event(c, gid, int(application_id), reviewer_id, 'information_requested', stamp)
                app = c.execute('SELECT user_id FROM staff_applications WHERE guild_id=? AND id=?', (gid, int(application_id))).fetchone()
                c.execute("INSERT INTO staff_app_dm_outbox(guild_id,application_id,user_id,kind,detail,created_at,updated_at) VALUES(?,?,?,'information_requested',?,?,?)", (gid, int(application_id), app['user_id'], note, stamp, stamp))
            c.commit(); return bool(change)
        except Exception:
            c.rollback(); raise


async def answer_information(db, guild_id, application_id, user_id, response):
    response = str(response or '').strip()
    if not 1 <= _units(response) <= MAX_ANSWER:
        raise ValueError(f'A response of 1–{MAX_ANSWER} units is required.')
    gid, uid = str(guild_id), str(user_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            app = c.execute("SELECT * FROM staff_applications WHERE guild_id=? AND id=? AND user_id=? AND status='information_requested'", (gid, int(application_id), uid)).fetchone()
            if not app:
                c.rollback(); return False
            # Preserve both the manager question and member response privately.
            answers = json.loads(app['answers']) if app['answers'] else {}
            history = answers.setdefault('_information', [])
            history.append({'request': app['information_request'], 'response': response})
            if len(history) > 20:
                raise ValueError('Information request limit reached.')
            stamp = now_epoch()
            c.execute("UPDATE staff_applications SET status='pending',answers=?,information_request=NULL,updated_at=? WHERE id=?",
                      (json.dumps(answers, ensure_ascii=False), stamp, app['id']))
            c.execute("UPDATE staff_app_dm_outbox SET state='resolved',resolution='superseded',updated_at=? WHERE guild_id=? AND application_id=? AND kind='information_requested' AND state='pending'", (stamp, gid, int(application_id)))
            latest_dm = c.execute('SELECT state FROM staff_app_dm_outbox WHERE guild_id=? AND application_id=? ORDER BY id DESC LIMIT 1', (gid, int(application_id))).fetchone()
            if latest_dm:
                c.execute('UPDATE staff_applications SET applicant_dm_state=? WHERE guild_id=? AND id=?', (latest_dm['state'], gid, int(application_id)))
            _event(c, gid, app['id'], uid, 'information_provided', stamp); c.commit(); return True
        except Exception:
            c.rollback(); raise


async def retry_onboarding_intent(db,guild_id,application_id,actor_id):
    """Explicitly requeue a skipped, idempotent onboarding dispatch after review."""
    gid=str(guild_id);stamp=now_epoch()
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            app=c.execute("SELECT 1 FROM staff_applications WHERE guild_id=? AND id=? AND status='accepted'",(gid,int(application_id))).fetchone()
            if not app:
                c.rollback();return False
            changed=c.execute("UPDATE staff_app_onboarding_intents SET state='pending',updated_at=?,last_error=NULL WHERE guild_id=? AND application_id=? AND state='skipped'",(stamp,gid,int(application_id))).rowcount
            if changed:
                _event(c,gid,int(application_id),actor_id,'onboarding_trigger_retry_requested',stamp)
            c.commit();return bool(changed)
        except Exception:
            c.rollback();raise


async def decide(db, guild_id, application_id, reviewer_id, decision, reason):
    """Record exactly one decision and acceptance role intents, without granting roles."""
    reason = str(reason or '').strip()
    if decision not in ('accepted', 'denied') or not 1 <= _units(reason) <= MAX_REASON:
        raise ValueError('Valid decision and reason required.')
    gid = str(guild_id)
    async with db._lock:
        c = db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            app = c.execute("SELECT * FROM staff_applications WHERE guild_id=? AND id=? AND status='pending'", (gid, int(application_id))).fetchone()
            if not app:
                c.rollback(); return False
            cfg = c.execute('SELECT accepted_role_ids,trigger_onboarding FROM staff_app_settings WHERE guild_id=?', (gid,)).fetchone()
            if not cfg:
                c.rollback(); return False
            raw_role_ids = json.loads(cfg['accepted_role_ids']) if cfg['accepted_role_ids'] else []
            if not isinstance(raw_role_ids, list) or len(raw_role_ids) > 25 or any(not isinstance(x, str) or not x.isdigit() for x in raw_role_ids):
                raise ValueError('Invalid configured role IDs.')
            role_ids = list(dict.fromkeys(raw_role_ids))
            stamp = now_epoch()
            c.execute('UPDATE staff_applications SET status=?,reviewer_id=?,decision_reason=?,decided_at=?,decision_dm_state=?,updated_at=? WHERE id=?',
                      (decision, str(reviewer_id), reason, stamp, 'pending', stamp, app['id']))
            if decision == 'accepted':
                for role_id in role_ids:
                    c.execute('INSERT OR IGNORE INTO staff_app_role_intents(guild_id,application_id,user_id,role_id,state,updated_at) VALUES(?,?,?,?,?,?)',
                              (gid, app['id'], app['user_id'], role_id, 'pending', stamp))
                if cfg['trigger_onboarding']:
                    c.execute("INSERT OR IGNORE INTO staff_app_onboarding_intents(guild_id,application_id,user_id,state,created_at,updated_at) VALUES(?,?,?,'pending',?,?)",
                              (gid, app['id'], app['user_id'], stamp, stamp))
            _event(c, gid, app['id'], reviewer_id, decision, stamp)
            c.execute('INSERT INTO staff_app_dm_outbox(guild_id,application_id,user_id,kind,detail,created_at,updated_at) VALUES(?,?,?,?,?,?,?)', (gid, app['id'], app['user_id'], decision, reason, stamp, stamp))
            c.commit(); return True
        except Exception:
            c.rollback(); raise


async def set_review_message(db, guild_id, application_id, channel_id, message_id):
    await db.execute('UPDATE staff_applications SET review_channel_id=?,review_message_id=?,updated_at=? WHERE guild_id=? AND id=?',
                     (str(channel_id), str(message_id), now_epoch(), str(guild_id), int(application_id)))


async def set_archive_message(db, guild_id, application_id, channel_id, message_id):
    await db.execute('UPDATE staff_applications SET archive_channel_id=?,archive_message_id=?,updated_at=? WHERE guild_id=? AND id=?',
                     (str(channel_id), str(message_id), now_epoch(), str(guild_id), int(application_id)))


async def set_dm_state(db, guild_id, application_id, field, state):
    if field not in ('applicant_dm_state', 'decision_dm_state'):
        raise ValueError('Invalid DM state field')
    await db.execute(f'UPDATE staff_applications SET {field}=?,updated_at=? WHERE guild_id=? AND id=?',
                     (str(state), now_epoch(), str(guild_id), int(application_id)))


async def set_role_apply_state(db, guild_id, application_id, state, error=None):
    await db.execute('UPDATE staff_applications SET role_apply_state=?,role_apply_error=?,updated_at=? WHERE guild_id=? AND id=?',
                     (str(state), (str(error)[:500] if error else None), now_epoch(), str(guild_id), int(application_id)))


async def pending_role_intents(db, guild_id, *, limit=25):
    rows = await db.fetchall("""SELECT i.*,a.status AS app_status FROM staff_app_role_intents i
        JOIN staff_applications a ON a.id=i.application_id AND a.guild_id=i.guild_id
        WHERE i.guild_id=? AND i.state IN ('pending','failed') AND a.status='accepted'
        ORDER BY i.application_id,i.role_id LIMIT ?""", (str(guild_id), int(limit)))
    return [dict(r) for r in rows]


async def mark_role_intent(db, guild_id, application_id, role_id, state, error=None):
    await db.execute('UPDATE staff_app_role_intents SET state=?,updated_at=?,error=? WHERE guild_id=? AND application_id=? AND role_id=?',
                     (str(state), now_epoch(), (str(error)[:500] if error else None), str(guild_id), int(application_id), str(role_id)))


async def list_application_history(db, guild_id, *, status=None, limit=15):
    """Return outcome metadata only; this review-history view must never load answers."""
    completed=('accepted','denied','departed')
    if status is not None and status not in completed:
        return []
    gid=str(guild_id)
    limit=max(1,min(int(limit),25))
    if status:
        rows=await db.fetchall(
            'SELECT id,user_id,status,submitted_at,updated_at FROM staff_applications WHERE guild_id=? AND status=? ORDER BY id DESC LIMIT ?',
            (gid,str(status),limit),
        )
    else:
        rows=await db.fetchall(
            "SELECT id,user_id,status,submitted_at,updated_at FROM staff_applications WHERE guild_id=? AND status IN ('accepted','denied','departed') ORDER BY id DESC LIMIT ?",
            (gid,limit),
        )
    return [dict(row) for row in rows]


async def list_applications(db, guild_id, *, status=None, limit=10):
    gid = str(guild_id)
    limit = max(1, min(int(limit), 25))
    if isinstance(status, (tuple, list, set, frozenset)):
        statuses = tuple(str(value) for value in status)
        if not statuses:
            return []
        placeholders = ','.join('?' for _ in statuses)
        rows = await db.fetchall(
            f'SELECT * FROM staff_applications WHERE guild_id=? AND status IN ({placeholders}) ORDER BY id DESC LIMIT ?',
            (gid, *statuses, limit),
        )
    elif status:
        rows = await db.fetchall('SELECT * FROM staff_applications WHERE guild_id=? AND status=? ORDER BY id DESC LIMIT ?', (gid, str(status), limit))
    else:
        rows = await db.fetchall('SELECT * FROM staff_applications WHERE guild_id=? ORDER BY id DESC LIMIT ?', (gid, limit))
    out = []
    for row in rows:
        data = dict(row)
        data['questions'] = json.loads(data['questions']) if data.get('questions') else []
        data['answers'] = json.loads(data['answers']) if data.get('answers') else {}
        out.append(data)
    return out


async def close_open_applications_for_departed_member(db,guild_id,user_id):
    """Close only open applications when configured; preserve answers/history."""
    gid,uid=str(guild_id),str(user_id);stamp=now_epoch()
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            cfg=c.execute('SELECT departure_policy FROM staff_app_settings WHERE guild_id=?',(gid,)).fetchone()
            if not cfg or cfg['departure_policy']!='close_open':
                c.rollback();return 0
            rows=c.execute("SELECT id FROM staff_applications WHERE guild_id=? AND user_id=? AND status IN ('draft','pending','information_requested')",(gid,uid)).fetchall()
            for row in rows:
                aid=int(row['id'])
                c.execute("UPDATE staff_applications SET status='departed',applicant_dm_state=CASE WHEN applicant_dm_state='pending' THEN 'resolved' ELSE applicant_dm_state END,updated_at=? WHERE guild_id=? AND id=?",(stamp,gid,aid))
                c.execute("UPDATE staff_app_dm_outbox SET state='resolved',updated_at=?,resolved_by='system',resolution='member_departed' WHERE guild_id=? AND application_id=? AND state='pending'",(stamp,gid,aid))
                _event(c,gid,aid,'system','member_departed',stamp)
            c.commit();return len(rows)
        except Exception:
            c.rollback();raise


async def stats(db, guild_id):
    gid = str(guild_id)
    rows = await db.fetchall('SELECT status,COUNT(*) AS n FROM staff_applications WHERE guild_id=? GROUP BY status', (gid,))
    counts = {r['status']: int(r['n']) for r in rows}
    for key in ('draft', 'pending', 'information_requested', 'accepted', 'denied', 'departed'):
        counts.setdefault(key, 0)
    counts['total'] = sum(counts.values())
    return counts
