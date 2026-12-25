"""Durable audit of operator changes without raw command arguments or secrets."""
from core.database import now_iso

async def begin(bot, operator_id, action, target=None):
    return await bot.db.execute('INSERT INTO su_audit(operator_id,action,target,result,created_at) VALUES(?,?,?,?,?)',(str(operator_id),action,target,'started',now_iso()))

async def finish(bot, audit_id, result):
    if result not in ('completed','rejected','failed'): raise ValueError('Invalid audit result')
    await bot.db.execute('UPDATE su_audit SET result=? WHERE id=?',(result,audit_id))

def finish_after_close(path, audit_id, result):
    """Update an audit result after the bot has deliberately closed its database."""
    if result not in ('completed','failed') or not path: raise ValueError('Invalid audit update')
    import sqlite3
    connection=sqlite3.connect(path,timeout=5)
    try:
        connection.execute('UPDATE su_audit SET result=? WHERE id=?',(result,audit_id))
        connection.commit()
    finally:
        connection.close()
