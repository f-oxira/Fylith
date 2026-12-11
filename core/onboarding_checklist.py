"""Additive role-specific onboarding checklist records.

This module does not change the existing notebook/resource completion state or
perform Discord side effects. Callers must authorise users before invoking it.
"""
from core.database import now_epoch


async def add_task(db,guild_id,role_id,title,required,actor_id):
    gid,rid=str(guild_id),str(role_id);title=title.strip()
    if not 1<=len(title)<=180:raise ValueError('Task title must be 1–180 characters.')
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            role=c.execute('SELECT 1 FROM staff_onboarding_roles WHERE guild_id=? AND role_id=?',(gid,rid)).fetchone()
            if not role:c.rollback();return None
            count=c.execute('SELECT COUNT(*) FROM onboarding_checklist_tasks WHERE guild_id=? AND role_id=? AND active=1',(gid,rid)).fetchone()[0]
            if count>=40:raise ValueError('Each role can have at most 40 active tasks.')
            stamp=now_epoch()
            task=c.execute('INSERT INTO onboarding_checklist_tasks(guild_id,role_id,title,required,created_at,created_by) VALUES(?,?,?,?,?,?)',(gid,rid,title,int(bool(required)),stamp,str(actor_id))).lastrowid
            c.execute("INSERT INTO staff_onboarding_events(guild_id,actor_id,role_id,kind,created_at,detail) VALUES(?,?,?,'checklist_task_added',?,?)",(gid,str(actor_id),rid,stamp,str(task)))
            c.commit();return task
        except Exception:c.rollback();raise


async def remove_task(db,guild_id,task_id,actor_id):
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE');gid=str(guild_id)
            row=c.execute('SELECT role_id FROM onboarding_checklist_tasks WHERE guild_id=? AND id=? AND active=1',(gid,int(task_id))).fetchone()
            if not row:c.rollback();return False
            c.execute('UPDATE onboarding_checklist_tasks SET active=0 WHERE guild_id=? AND id=?',(gid,int(task_id)))
            c.execute("INSERT INTO staff_onboarding_events(guild_id,actor_id,role_id,kind,created_at,detail) VALUES(?,?,?,'checklist_task_removed',?,?)",(gid,str(actor_id),row['role_id'],now_epoch(),str(task_id)))
            c.commit();return True
        except Exception:c.rollback();raise


async def set_progress(db,guild_id,user_id,task_id,completed,actor_id,*,manager_override=False,reason=''):
    """Persist a task update with an audit event. Caller handles Discord roles."""
    gid,uid=str(guild_id),str(user_id)
    reason=reason.strip()
    if manager_override and not 1<=len(reason)<=500:raise ValueError('A manager override reason of 1–500 characters is required.')
    if not manager_override and str(actor_id)!=uid:raise ValueError('Only the member can update their own checklist.')
    async with db._lock:
        c=db._conn
        try:
            c.execute('BEGIN IMMEDIATE')
            task=c.execute('SELECT * FROM onboarding_checklist_tasks WHERE guild_id=? AND id=? AND active=1',(gid,int(task_id))).fetchone()
            member=c.execute('SELECT * FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid)).fetchone()
            if not task or not member or task['role_id']!=member['role_id'] or member['status'] not in ('accepted','completed'):
                c.rollback();return False
            stamp=now_epoch()
            c.execute('''INSERT INTO onboarding_checklist_progress(task_id,guild_id,user_id,completed,updated_at,actor_id) VALUES(?,?,?,?,?,?)
                ON CONFLICT(task_id,guild_id,user_id) DO UPDATE SET completed=excluded.completed,updated_at=excluded.updated_at,actor_id=excluded.actor_id''',(int(task_id),gid,uid,int(bool(completed)),stamp,str(actor_id)))
            kind='checklist_override' if manager_override else 'checklist_updated'
            detail=f"task:{task_id} completed:{int(bool(completed))}"+(' reason:'+reason if manager_override else '')
            c.execute('INSERT INTO staff_onboarding_events(guild_id,user_id,actor_id,role_id,kind,created_at,detail) VALUES(?,?,?,?,?,?,?)',(gid,uid,str(actor_id),task['role_id'],kind,stamp,detail))
            c.commit();return True
        except Exception:c.rollback();raise


async def progress(db,guild_id,user_id):
    gid,uid=str(guild_id),str(user_id)
    member=await db.fetchone('SELECT role_id,status,notebook_state,resources_state FROM staff_onboarding_members WHERE guild_id=? AND user_id=?',(gid,uid))
    if not member or member['status'] not in ('accepted','completed'):return None,[]
    rows=await db.fetchall('''SELECT t.id,t.title,t.required,COALESCE(p.completed,0) AS completed FROM onboarding_checklist_tasks t
        LEFT JOIN onboarding_checklist_progress p ON p.task_id=t.id AND p.guild_id=t.guild_id AND p.user_id=?
        WHERE t.guild_id=? AND t.role_id=? AND t.active=1 ORDER BY t.id''',(uid,gid,member['role_id']))
    return member,rows
