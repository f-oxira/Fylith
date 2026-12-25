"""SQLite database layer for the Discord bot.

The database lives locally; use a durable host volume and arrange backups.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import logging
from pathlib import Path
from core.loa_state import OPEN_SQL
from datetime import datetime, timezone
from typing import Any, Optional


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def now_epoch() -> int:
    return int(datetime.now(timezone.utc).timestamp())


SCHEMA = """
CREATE TABLE IF NOT EXISTS su_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, operator_id TEXT NOT NULL, action TEXT NOT NULL, target TEXT, result TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS loa_public_lists (guild_id TEXT NOT NULL,channel_id TEXT NOT NULL,message_id TEXT PRIMARY KEY,page INTEGER NOT NULL DEFAULT 0,content_hash TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS loa_reminders (application_id INTEGER NOT NULL, end_date TEXT NOT NULL, days_before INTEGER NOT NULL, recipient TEXT NOT NULL, sent_at TEXT NOT NULL, PRIMARY KEY(application_id,end_date,days_before,recipient));
CREATE TABLE IF NOT EXISTS loa_role_config (guild_id TEXT PRIMARY KEY,role_id TEXT NOT NULL,policy_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS loa_effects (guild_id TEXT NOT NULL,user_id TEXT NOT NULL,role_id TEXT NOT NULL,role_state TEXT NOT NULL DEFAULT 'new',nick_state TEXT NOT NULL DEFAULT 'new',base_nick TEXT,last_error TEXT,PRIMARY KEY(guild_id,user_id));
CREATE TABLE IF NOT EXISTS loa_decision_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT,application_id INTEGER NOT NULL,guild_id TEXT NOT NULL,user_id TEXT NOT NULL,start_date TEXT NOT NULL,end_date TEXT NOT NULL,status TEXT NOT NULL,reviewer_id TEXT,reviewed_at TEXT,event_type TEXT,sent_at TEXT);
CREATE TABLE IF NOT EXISTS loa_pending_role_config (guild_id TEXT PRIMARY KEY,role_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS loa_pending_effects (guild_id TEXT NOT NULL,user_id TEXT NOT NULL,role_id TEXT NOT NULL,role_state TEXT NOT NULL DEFAULT 'new',last_error TEXT,PRIMARY KEY(guild_id,user_id));
CREATE TABLE IF NOT EXISTS loa_settings (guild_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS loa_decision_settings (guild_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS loa_applications (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, user_id TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, reviewer_id TEXT, review_comment TEXT, reviewed_at TEXT, request_note TEXT);

CREATE TABLE IF NOT EXISTS ticket_status_history (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL, action TEXT NOT NULL, actor_id TEXT, occurred_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_ticket_status_history ON ticket_status_history(guild_id,ticket_id,id);
CREATE TABLE IF NOT EXISTS ticket_handover_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL,
 channel_id TEXT NOT NULL, source_category_id TEXT, target_category_id TEXT NOT NULL,
 actor_id TEXT NOT NULL, previous_claim_id TEXT, reason TEXT NOT NULL, info TEXT NOT NULL,
 before_overwrites TEXT, desired_overwrites TEXT, target_baseline TEXT,
 state TEXT NOT NULL DEFAULT 'prepared', message_id TEXT, created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, error TEXT
);
CREATE INDEX IF NOT EXISTS idx_ticket_handover_pending ON ticket_handover_history(guild_id,state,ticket_id,id);
CREATE TABLE IF NOT EXISTS ticket_recreate_jobs (ticket_id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, previous_channel_id TEXT NOT NULL, state TEXT NOT NULL, channel_id TEXT, marker TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ticket_restore_jobs (ticket_id INTEGER NOT NULL,guild_id TEXT NOT NULL,channel_id TEXT NOT NULL,transcript_hash TEXT NOT NULL,nonce TEXT NOT NULL,next_part INTEGER NOT NULL DEFAULT 0,state TEXT NOT NULL,pending_webhook_id TEXT,updated_at TEXT NOT NULL,PRIMARY KEY(ticket_id,channel_id));
CREATE TABLE IF NOT EXISTS ticket_reopen_snapshots (ticket_id INTEGER PRIMARY KEY, name TEXT NOT NULL, topic TEXT, overwrites_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scheduled_giveaways (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, host_id TEXT NOT NULL, channel_id TEXT NOT NULL, prize TEXT NOT NULL, duration INTEGER NOT NULL, winner_count INTEGER NOT NULL, requirements TEXT, start_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'scheduled', giveaway_id INTEGER, created_at TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS ticket_panel_questions (guild_id TEXT NOT NULL,message_id TEXT NOT NULL,position INTEGER NOT NULL,label TEXT NOT NULL,style TEXT NOT NULL,required INTEGER NOT NULL,max_length INTEGER NOT NULL,PRIMARY KEY(guild_id,message_id,position));
CREATE TABLE IF NOT EXISTS manager_health_channels (guild_id TEXT PRIMARY KEY,channel_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reaction_roles (guild_id TEXT NOT NULL,channel_id TEXT NOT NULL,message_id TEXT NOT NULL,emoji_key TEXT NOT NULL,emoji_display TEXT NOT NULL,role_id TEXT NOT NULL,policy_hash TEXT NOT NULL,PRIMARY KEY(guild_id,message_id,emoji_key),UNIQUE(guild_id,role_id));
CREATE TABLE IF NOT EXISTS reaction_role_grants (guild_id TEXT NOT NULL,role_id TEXT NOT NULL,user_id TEXT NOT NULL,PRIMARY KEY(guild_id,role_id,user_id));
CREATE TABLE IF NOT EXISTS fylith_guild_setup (
    guild_id TEXT PRIMARY KEY,
    initialized_by TEXT NOT NULL,
    initialized_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS configs (
    guild_id   TEXT PRIMARY KEY,
    data       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id               TEXT NOT NULL,
    channel_id             TEXT NOT NULL UNIQUE,
    message_id             TEXT,
    ticket_type            TEXT NOT NULL,
    creator_id             TEXT NOT NULL,
    category_id            TEXT,
    subject                TEXT,
    status                 TEXT NOT NULL DEFAULT 'open',
    staff_id               TEXT,
    claim_by               TEXT,
    claim_at               TEXT,
    claim_reason           TEXT,
    created_at             TEXT NOT NULL,
    closed_at              TEXT,
    closed_by              TEXT,
    transcript_channel_id  TEXT,
    transcript_message_id  TEXT,
    transcript_drive_file_id TEXT,
    transcript_dm_status   TEXT
);

CREATE TABLE IF NOT EXISTS giveaways (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id           TEXT NOT NULL,
    prize              TEXT NOT NULL,
    host_id            TEXT NOT NULL,
    host_name          TEXT,
    message_id         TEXT,
    channel_id         TEXT,
    duration           INTEGER NOT NULL,
    winner_count       INTEGER NOT NULL,
    participants       TEXT NOT NULL DEFAULT '[]',
    winners            TEXT NOT NULL DEFAULT '[]',
    previous_winners   TEXT NOT NULL DEFAULT '[]',
    status             TEXT NOT NULL DEFAULT 'active',
    ends_at            TEXT,
    ends_at_epoch      INTEGER,
    winner_tickets     TEXT NOT NULL DEFAULT '{}',
    requirements       TEXT,
    created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS winner_ticket_jobs (
    giveaway_id INTEGER NOT NULL,
    winner_id TEXT NOT NULL,
    state TEXT NOT NULL,
    channel_id TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(giveaway_id, winner_id)
);

CREATE TABLE IF NOT EXISTS role_blacklist (
    guild_id TEXT NOT NULL, system TEXT NOT NULL, role_id TEXT NOT NULL,
    reason TEXT, staff_id TEXT NOT NULL, added_at TEXT NOT NULL,
    PRIMARY KEY(guild_id,system,role_id)
);

CREATE TABLE IF NOT EXISTS giveaway_blacklist (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  TEXT NOT NULL,
    user_id   TEXT NOT NULL,
    reason    TEXT,
    staff_id  TEXT,
    added_at  TEXT NOT NULL,
    UNIQUE (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS ticket_blacklist (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  TEXT NOT NULL,
    user_id   TEXT NOT NULL,
    reason    TEXT,
    staff_id  TEXT,
    added_at  TEXT NOT NULL,
    UNIQUE (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS event_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   TEXT,
    event      TEXT NOT NULL,
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tickets_creator  ON tickets (guild_id, creator_id, status);
CREATE INDEX IF NOT EXISTS idx_tickets_channel  ON tickets (channel_id);
CREATE INDEX IF NOT EXISTS idx_giveaways_status ON giveaways (guild_id, status);
CREATE INDEX IF NOT EXISTS idx_giveaways_message ON giveaways (message_id);
CREATE INDEX IF NOT EXISTS idx_gw_blacklist     ON giveaway_blacklist (guild_id);
CREATE INDEX IF NOT EXISTS idx_ticket_blacklist ON ticket_blacklist (guild_id);
"""


class Database:
    """Async-safe SQLite wrapper (single connection, serialised via a lock)."""

    def __init__(self, path: str = "data/bot.sqlite3"):
        self.path = path
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = asyncio.Lock()
        # One-process coordination between winner-ticket state changes and
        # Active Ticket role reconciliation for the same member.
        self._winner_role_locks = {}

    def winner_role_lock(self, guild_id, user_id):
        return self._winner_role_locks.setdefault((str(guild_id),str(user_id)),asyncio.Lock())

    # ------------------------------------------------------------------ #
    def _ensure_dir(self) -> None:
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _backup_before_loa_migration(self):
        """Online SQLite backup, including WAL, before the first repair migration."""
        if self.path == ':memory:':return None
        path=Path(self.path).resolve()
        if not path.exists() or path.stat().st_size==0:return None
        source=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=10)
        try:
            has_marker=source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
            if has_marker and source.execute("SELECT 1 FROM schema_migrations WHERE name='loa_repair_v1'").fetchone():return None
            if source.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('Database integrity check failed before migration; no changes made.')
            folder=path.parent/'backups';folder.mkdir(mode=0o700,parents=True,exist_ok=True)
            import tempfile
            fd,name=tempfile.mkstemp(prefix='bot-before-loa-repair-',suffix='.sqlite3',dir=folder);os.close(fd)
            target=sqlite3.connect(name)
            try:
                source.backup(target)
                if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('Database backup integrity check failed; migration aborted.')
            except Exception:
                target.close();os.unlink(name);raise
            target.close()
            logging.getLogger('bot.database').info('Pre-migration database backup created: %s',name)
            return name
        finally:source.close()

    def _migrate_loa_repair(self):
        """Transactional duplicate repair + uniqueness, preserving old records."""
        c=self._conn
        c.execute('BEGIN IMMEDIATE')
        try:
            c.execute('CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)')
            if not c.execute("SELECT 1 FROM schema_migrations WHERE name='loa_repair_v1'").fetchone():
                # The user chose to retain the newest open row. End, never delete,
                # older rows and queue existing duplicate notices/DMs.
                c.execute("""UPDATE loa_applications SET status='ended',end_cause='duplicate',ended_at=?,end_notice_sent_at=NULL,duplicate_dm_sent_at=NULL
                    WHERE """+OPEN_SQL+""" AND id NOT IN (SELECT MAX(id) FROM loa_applications WHERE """+OPEN_SQL+""" GROUP BY guild_id,user_id)""",(now_iso(),))
                c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_loa_one_open ON loa_applications(guild_id,user_id) WHERE "+OPEN_SQL)
                c.execute("CREATE INDEX IF NOT EXISTS idx_loa_active_lookup ON loa_applications(guild_id,status,start_date,end_date,user_id)")
                c.execute("INSERT INTO schema_migrations(name,applied_at) VALUES('loa_repair_v1',?)",(now_iso(),))
            c.commit()
        except Exception:
            c.rollback();raise

    async def init(self) -> None:
        async with self._lock:
            if self._conn is None:
                self._ensure_dir()
                self._backup_before_loa_migration()
                self._conn = self._connect()
            self._conn.executescript(SCHEMA)
            from core.event_strike_schema import SCHEMA as EVENT_STRIKE_SCHEMA
            self._conn.executescript(EVENT_STRIKE_SCHEMA)
            from core.moderation_schema import SCHEMA as MODERATION_SCHEMA
            self._conn.executescript(MODERATION_SCHEMA)
            from core.aio_update_schema import SCHEMA as AIO_UPDATE_SCHEMA
            self._conn.executescript(AIO_UPDATE_SCHEMA)
            self._conn.execute("UPDATE aio_channel_intents SET state='uncertain' WHERE state='creating'")
            strike_columns={r[1] for r in self._conn.execute('PRAGMA table_info(strike_settings)')}
            if 'maximum_alert_role_id' not in strike_columns:
                self._conn.execute('ALTER TABLE strike_settings ADD COLUMN maximum_alert_role_id TEXT')
            from core.private_review_schema import SCHEMA as PRIVATE_REVIEW_SCHEMA
            self._conn.executescript(PRIVATE_REVIEW_SCHEMA)
            from core.applications_schema import SCHEMA as APPLICATIONS_SCHEMA
            self._conn.executescript(APPLICATIONS_SCHEMA)
            app_settings_cols={r[1] for r in self._conn.execute('PRAGMA table_info(staff_app_settings)')}
            if 'panel_message_id' not in app_settings_cols:
                self._conn.execute('ALTER TABLE staff_app_settings ADD COLUMN panel_message_id TEXT')
            if 'departure_policy' not in app_settings_cols:
                self._conn.execute("ALTER TABLE staff_app_settings ADD COLUMN departure_policy TEXT NOT NULL DEFAULT 'retain'")
            app_cols={r[1] for r in self._conn.execute('PRAGMA table_info(staff_applications)')}
            for col,decl in [('review_message_id','TEXT'),('review_channel_id','TEXT'),('archive_message_id','TEXT'),('archive_channel_id','TEXT'),('applicant_dm_state',"TEXT NOT NULL DEFAULT 'none'"),('decision_dm_state',"TEXT NOT NULL DEFAULT 'none'"),('role_apply_state',"TEXT NOT NULL DEFAULT 'none'"),('role_apply_error','TEXT')]:
                if col not in app_cols:self._conn.execute(f'ALTER TABLE staff_applications ADD COLUMN {col} {decl}')
            intent_cols={r[1] for r in self._conn.execute('PRAGMA table_info(staff_app_role_intents)')}
            for col,decl in [('updated_at','INTEGER'),('error','TEXT')]:
                if col not in intent_cols:self._conn.execute(f'ALTER TABLE staff_app_role_intents ADD COLUMN {col} {decl}')
            self._conn.execute('CREATE INDEX IF NOT EXISTS staff_app_role_intents_state ON staff_app_role_intents(guild_id,state,application_id)')
            self._conn.execute('CREATE INDEX IF NOT EXISTS staff_applications_status ON staff_applications(guild_id,status,id)')
            # observe() is an idempotent database transition; a crashed trigger
            # dispatch can therefore be safely reclaimed after process restart.
            self._conn.execute("UPDATE staff_app_onboarding_intents SET state='pending',updated_at=strftime('%s','now'),last_error='Recovered interrupted idempotent onboarding dispatch' WHERE state='processing'")
            from core.ticket_assistance_schema import SCHEMA as TICKET_ASSISTANCE_SCHEMA
            self._conn.executescript(TICKET_ASSISTANCE_SCHEMA)
            from core.ping_protection_schema import SCHEMA as PING_PROTECTION_SCHEMA
            self._conn.executescript(PING_PROTECTION_SCHEMA)
            from core.winner_deadline_schema import SCHEMA as WINNER_DEADLINE_SCHEMA
            self._conn.executescript(WINNER_DEADLINE_SCHEMA)
            archive_columns={r[1] for r in self._conn.execute('PRAGMA table_info(winner_deadline_archive_jobs)')}
            if 'ticket_closed_at' not in archive_columns:
                self._conn.execute('ALTER TABLE winner_deadline_archive_jobs ADD COLUMN ticket_closed_at TEXT')
                self._conn.execute("UPDATE winner_deadline_archive_jobs SET state='paused',last_error='Legacy archive intent needs manual review' WHERE state NOT IN ('complete','resolved','cancelled')")
            from core.staff_onboarding_schema import SCHEMA as STAFF_ONBOARDING_SCHEMA
            self._conn.executescript(STAFF_ONBOARDING_SCHEMA)
            onboarding_settings_columns={r[1] for r in self._conn.execute('PRAGMA table_info(staff_onboarding_settings)')}
            for column,definition in (('panel_mode',"TEXT NOT NULL DEFAULT 'shared'"),('guide_channel_id','TEXT'),('panel_title',"TEXT NOT NULL DEFAULT 'Welcome to the staff team'"),('panel_description',"TEXT NOT NULL DEFAULT 'Congratulations! Are you ready to begin staff onboarding?\n\nYes creates your private notebook and delivers your resources. No leaves onboarding declined until an administrator restarts it.'")):
                if column not in onboarding_settings_columns:self._conn.execute(f'ALTER TABLE staff_onboarding_settings ADD COLUMN {column} {definition}')
            onboarding_role_columns={r[1] for r in self._conn.execute('PRAGMA table_info(staff_onboarding_roles)')}
            if 'completion_role_ids' not in onboarding_role_columns:
                self._conn.execute("ALTER TABLE staff_onboarding_roles ADD COLUMN completion_role_ids TEXT NOT NULL DEFAULT '[]'")
            self._conn.execute("UPDATE staff_onboarding_completion_role_intents SET state='uncertain',error='Interrupted role assignment requires manager reconciliation' WHERE state='applying'")
            onboarding_member_columns={r[1] for r in self._conn.execute('PRAGMA table_info(staff_onboarding_members)')}
            if 'panel_channel_id' not in onboarding_member_columns:
                self._conn.execute('ALTER TABLE staff_onboarding_members ADD COLUMN panel_channel_id TEXT')
            if 'trigger_role_id' not in onboarding_member_columns:
                self._conn.execute('ALTER TABLE staff_onboarding_members ADD COLUMN trigger_role_id TEXT')
            # The normal onboarding panel belongs in the configured onboarding
            # channel. Upgrade legacy private-thread defaults once; managers can
            # still explicitly opt back into private threads with /onboarding configure.
            self._conn.execute('CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)')
            if not self._conn.execute("SELECT 1 FROM schema_migrations WHERE name='onboarding_shared_panel_default_v1'").fetchone():
                self._conn.execute('SAVEPOINT onboarding_shared_panel_default_v1')
                try:
                    self._conn.execute("UPDATE staff_onboarding_settings SET panel_mode='shared',baseline_ready=0 WHERE panel_mode='private'")
                    self._conn.execute("INSERT INTO schema_migrations(name,applied_at) VALUES('onboarding_shared_panel_default_v1',?)",(now_iso(),))
                    self._conn.execute('RELEASE SAVEPOINT onboarding_shared_panel_default_v1')
                except Exception:
                    self._conn.execute('ROLLBACK TO SAVEPOINT onboarding_shared_panel_default_v1')
                    self._conn.execute('RELEASE SAVEPOINT onboarding_shared_panel_default_v1')
                    raise
            if not self._conn.execute("SELECT 1 FROM schema_migrations WHERE name='onboarding_notebook_welcome_v1'").fetchone():
                self._conn.execute('SAVEPOINT onboarding_notebook_welcome_v1')
                try:
                    self._conn.execute("UPDATE staff_onboarding_roles SET notebook_template='【📗】{username}-notebook' WHERE notebook_template='{emoji}-{username}-notebook'")
                    self._conn.execute("""UPDATE staff_onboarding_members
                        SET notebook_state=CASE WHEN notebook_id IS NOT NULL AND notebook_state='ready' THEN 'dirty' ELSE notebook_state END,
                            resources_state=CASE WHEN resources_message_id IS NOT NULL AND resources_state IN ('sent','parts') THEN 'dirty' ELSE resources_state END,
                            updated_at=?
                        WHERE status NOT IN ('removed','cancelled') AND (
                            (notebook_id IS NOT NULL AND notebook_state='ready' AND role_id IN (SELECT role_id FROM staff_onboarding_roles WHERE guild_id=staff_onboarding_members.guild_id AND notebook_template='【📗】{username}-notebook'))
                            OR (resources_message_id IS NOT NULL AND resources_state IN ('sent','parts'))
                        )""",(now_epoch(),))
                    self._conn.execute("INSERT INTO schema_migrations(name,applied_at) VALUES('onboarding_notebook_welcome_v1',?)",(now_iso(),))
                    self._conn.execute('RELEASE SAVEPOINT onboarding_notebook_welcome_v1')
                except Exception:
                    self._conn.execute('ROLLBACK TO SAVEPOINT onboarding_notebook_welcome_v1')
                    self._conn.execute('RELEASE SAVEPOINT onboarding_notebook_welcome_v1')
                    raise
            handover_columns={r[1] for r in self._conn.execute('PRAGMA table_info(ticket_handover_history)')}
            for column in ('before_overwrites','desired_overwrites','target_baseline'):
                if column not in handover_columns:self._conn.execute(f'ALTER TABLE ticket_handover_history ADD COLUMN {column} TEXT')
            from core.category_refresh_schema import SCHEMA as CATEGORY_REFRESH_SCHEMA
            self._conn.executescript(CATEGORY_REFRESH_SCHEMA)
            refresh_columns={r[1] for r in self._conn.execute('PRAGMA table_info(ticket_category_refresh)')}
            for column in ('pending_staff_id','pending_claim_before'):
                if column not in refresh_columns:self._conn.execute(f'ALTER TABLE ticket_category_refresh ADD COLUMN {column} TEXT')
            refresh_audit_columns={r[1] for r in self._conn.execute('PRAGMA table_info(ticket_category_refresh_audit)')}
            for column in ('pending_staff_id','pending_claim_before','pending_claim_after'):
                if column not in refresh_audit_columns:self._conn.execute(f'ALTER TABLE ticket_category_refresh_audit ADD COLUMN {column} TEXT')
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(giveaways)")}
            if "created_by" not in columns:
                self._conn.execute("ALTER TABLE giveaways ADD COLUMN created_by TEXT")
            ticket_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(tickets)")}
            if "close_due_at" not in ticket_columns:
                self._conn.execute("ALTER TABLE tickets ADD COLUMN close_due_at INTEGER")
            for column, declaration in [('reopened_by','TEXT'), ('reopened_at','TEXT'), ('priority', "TEXT NOT NULL DEFAULT 'normal'"), ('tag', 'TEXT'), ('last_activity_at', 'INTEGER'), ('inactivity_reminded_at', 'INTEGER'), ('close_request_message_id','TEXT'), ('close_requested_by','TEXT'), ('closed_actor_id','TEXT'), ('reopened_manager_only','INTEGER NOT NULL DEFAULT 0'), ('is_test','INTEGER NOT NULL DEFAULT 0')]:
                if column not in ticket_columns:
                    self._conn.execute(f"ALTER TABLE tickets ADD COLUMN {column} {declaration}")
            self._conn.execute("UPDATE tickets SET last_activity_at=? WHERE last_activity_at IS NULL AND status='open'", (now_epoch(),))
            recreate_columns={r[1] for r in self._conn.execute('PRAGMA table_info(ticket_recreate_jobs)')}
            for column in ('marker','category_snapshot','category_snapshot_category_id'):
                if column not in recreate_columns:self._conn.execute(f'ALTER TABLE ticket_recreate_jobs ADD COLUMN {column} TEXT')
            if 'actual_actor_id' not in {r[1] for r in self._conn.execute('PRAGMA table_info(ticket_status_history)')}:
                self._conn.execute('ALTER TABLE ticket_status_history ADD COLUMN actual_actor_id TEXT')
            self._conn.execute('DROP TRIGGER IF EXISTS ticket_history_closed')
            self._conn.execute('DROP TRIGGER IF EXISTS ticket_actions_closed')
            self._conn.execute('DROP TRIGGER IF EXISTS ticket_actions_created')
            self._conn.executescript("""
                CREATE TRIGGER IF NOT EXISTS tickets_set_activity AFTER INSERT ON tickets WHEN NEW.last_activity_at IS NULL BEGIN UPDATE tickets SET last_activity_at=CAST(strftime('%s','now') AS INTEGER) WHERE id=NEW.id; END;
                CREATE TABLE IF NOT EXISTS suggestions (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, author_id TEXT NOT NULL, content TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', message_id TEXT, channel_id TEXT, reviewed_by TEXT, review_note TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS suggestion_votes (suggestion_id INTEGER NOT NULL, user_id TEXT NOT NULL, vote INTEGER NOT NULL CHECK(vote IN (-1,1)), PRIMARY KEY(suggestion_id,user_id));
                CREATE INDEX IF NOT EXISTS idx_suggestion_message ON suggestions(guild_id, message_id);
            """)
            suggestion_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(suggestions)")}
            for column in ('review_channel_id', 'review_message_id'):
                if column not in suggestion_columns:
                    self._conn.execute(f"ALTER TABLE suggestions ADD COLUMN {column} TEXT")
            if "claim_snapshot" not in ticket_columns:
                self._conn.execute("ALTER TABLE tickets ADD COLUMN claim_snapshot TEXT")
            self._conn.execute("CREATE TABLE IF NOT EXISTS staff_weekly_baseline (guild_id TEXT NOT NULL, user_id TEXT NOT NULL, tickets INTEGER NOT NULL DEFAULT 0, giveaways INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id,user_id))")
            self._conn.execute("CREATE TABLE IF NOT EXISTS ping_roles (guild_id TEXT NOT NULL, role_id TEXT NOT NULL, emoji TEXT NOT NULL, PRIMARY KEY(guild_id,role_id), UNIQUE(guild_id,emoji))")
            self._conn.execute("CREATE TABLE IF NOT EXISTS ping_category_roles (guild_id TEXT NOT NULL, category_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY(guild_id,category_id,role_id))")
            self._conn.execute("CREATE TABLE IF NOT EXISTS ping_panels (guild_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, message_id TEXT NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS admin_log_config (guild_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS admin_command_attempts (id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, actor_id TEXT NOT NULL, target_id TEXT NOT NULL, action TEXT NOT NULL, kind TEXT NOT NULL, amount INTEGER NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS staff_list_posts (guild_id TEXT NOT NULL, channel_id TEXT NOT NULL, message_id TEXT PRIMARY KEY, kind TEXT NOT NULL, next_check INTEGER NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS staff_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            if not self._conn.execute("SELECT 1 FROM staff_meta WHERE key='weekly_initialized'").fetchone():
                self._conn.execute("""INSERT INTO staff_weekly_baseline(guild_id,user_id,tickets,giveaways)
                    SELECT guild_id, user_id, SUM(tickets), SUM(giveaways) FROM (
                       SELECT guild_id, closed_by AS user_id, COUNT(*) AS tickets, 0 AS giveaways FROM tickets
                       WHERE status='closed' AND is_test=0 AND closed_by IS NOT NULL AND closed_by!=creator_id GROUP BY guild_id,closed_by
                       UNION ALL SELECT guild_id,host_id,0,COUNT(*) FROM giveaways WHERE host_id IS NOT NULL GROUP BY guild_id,host_id
                    ) GROUP BY guild_id,user_id""")
                self._conn.execute("INSERT INTO staff_meta(key,value) VALUES ('weekly_initialized',?)", (now_iso(),))
            self._conn.execute("CREATE TABLE IF NOT EXISTS ticket_action_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, ticket_id INTEGER NOT NULL, action TEXT NOT NULL, actor_id TEXT NOT NULL, UNIQUE(ticket_id,action))")
            if 'delta' not in {r[1] for r in self._conn.execute("PRAGMA table_info(ticket_action_events)")}:
                self._conn.execute("ALTER TABLE ticket_action_events ADD COLUMN delta INTEGER NOT NULL DEFAULT 1")
            self._conn.execute("CREATE TABLE IF NOT EXISTS staff_adjustments (guild_id TEXT NOT NULL, user_id TEXT NOT NULL, tickets_total INTEGER NOT NULL DEFAULT 0, tickets_weekly INTEGER NOT NULL DEFAULT 0, giveaways_total INTEGER NOT NULL DEFAULT 0, giveaways_weekly INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id,user_id))")
            self._conn.execute("CREATE TABLE IF NOT EXISTS staff_adjustment_audit (id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL, user_id TEXT NOT NULL, manager_id TEXT NOT NULL, kind TEXT NOT NULL, delta INTEGER NOT NULL, created_at TEXT NOT NULL)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ticket_actions_actor ON ticket_action_events(guild_id,actor_id,seq)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS ticket_action_resets (guild_id TEXT NOT NULL, boundary INTEGER NOT NULL)")
            job_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(winner_ticket_jobs)")}
            if 'claim_snapshot' not in job_columns:
                self._conn.execute('ALTER TABLE winner_ticket_jobs ADD COLUMN claim_snapshot TEXT')
            for name in ('category_snapshot','category_snapshot_category_id'):
                if name not in job_columns:self._conn.execute(f'ALTER TABLE winner_ticket_jobs ADD COLUMN {name} TEXT')
            if not self._conn.execute("SELECT 1 FROM staff_meta WHERE key='ticket_actions_initialized'").fetchone():
                self._conn.execute("INSERT OR IGNORE INTO ticket_action_events(guild_id,ticket_id,action,actor_id) SELECT guild_id,id,'created',creator_id FROM tickets WHERE ticket_type != 'winner' AND is_test=0 ORDER BY id")
                self._conn.execute("INSERT OR IGNORE INTO ticket_action_events(guild_id,ticket_id,action,actor_id) SELECT guild_id,id,'closed',closed_by FROM tickets WHERE status='closed' AND is_test=0 AND closed_by IS NOT NULL ORDER BY id")
                self._conn.execute("INSERT INTO ticket_action_resets(guild_id,boundary) SELECT guild_id,MAX(seq) FROM ticket_action_events GROUP BY guild_id")
                self._conn.execute("INSERT INTO staff_meta(key,value) VALUES ('ticket_actions_initialized',?)", (now_iso(),))
            if 'event_type' not in {r[1] for r in self._conn.execute("PRAGMA table_info(loa_decision_outbox)")}:
                self._conn.execute("ALTER TABLE loa_decision_outbox ADD COLUMN event_type TEXT")
            self._conn.execute("DROP TRIGGER IF EXISTS loa_decision_outbox_insert")
            self._conn.executescript("""
                CREATE TRIGGER IF NOT EXISTS loa_decision_outbox_insert AFTER UPDATE OF status ON loa_applications
                WHEN OLD.status IN ('pending','extension_requested','cancellation_requested') AND NEW.status IN ('approved','denied','cancelled') BEGIN
                    INSERT INTO loa_decision_outbox(application_id,guild_id,user_id,start_date,end_date,status,reviewer_id,reviewed_at,event_type)
                    VALUES(NEW.id,NEW.guild_id,NEW.user_id,NEW.start_date,NEW.end_date,NEW.status,NEW.reviewer_id,NEW.reviewed_at,
                    CASE WHEN OLD.status='extension_requested' AND NEW.end_date>OLD.end_date THEN 'Extension approved'
                         WHEN OLD.status='extension_requested' THEN 'Extension denied'
                         WHEN OLD.status='cancellation_requested' AND NEW.status='cancelled' THEN 'Cancellation approved'
                         WHEN OLD.status='cancellation_requested' THEN 'Cancellation denied'
                         WHEN NEW.status='approved' THEN 'Application approved' ELSE 'Application denied' END);
                END;
                CREATE TRIGGER IF NOT EXISTS ticket_history_closed AFTER UPDATE OF status ON tickets WHEN OLD.status!='closed' AND NEW.status='closed' BEGIN
                    INSERT INTO ticket_status_history(guild_id,ticket_id,action,actor_id,occurred_at,actual_actor_id) VALUES(NEW.guild_id,NEW.id,'closed',NEW.closed_by,COALESCE(NEW.closed_at,strftime('%Y-%m-%d %H:%M:%S UTC','now')),NEW.closed_actor_id);
                END;
                CREATE TRIGGER IF NOT EXISTS ticket_history_reopened AFTER UPDATE OF status ON tickets WHEN OLD.status='closed' AND NEW.status='open' BEGIN
                    INSERT INTO ticket_status_history(guild_id,ticket_id,action,actor_id,occurred_at) VALUES(NEW.guild_id,NEW.id,'reopened',NEW.reopened_by,COALESCE(NEW.reopened_at,strftime('%Y-%m-%d %H:%M:%S UTC','now')));
                END;
                CREATE TRIGGER IF NOT EXISTS ticket_actions_created AFTER INSERT ON tickets WHEN NEW.ticket_type != 'winner' AND NEW.is_test=0 BEGIN
                    INSERT OR IGNORE INTO ticket_action_events(guild_id,ticket_id,action,actor_id) VALUES(NEW.guild_id,NEW.id,'created',NEW.creator_id);
                END;
                CREATE TRIGGER IF NOT EXISTS ticket_actions_closed AFTER UPDATE OF status ON tickets WHEN OLD.status != 'closed' AND NEW.status='closed' AND NEW.closed_by IS NOT NULL AND NEW.is_test=0 BEGIN
                    INSERT INTO ticket_action_events(guild_id,ticket_id,action,actor_id) VALUES(NEW.guild_id,NEW.id,CASE WHEN EXISTS(SELECT 1 FROM ticket_action_events WHERE ticket_id=NEW.id AND action='closed') THEN 'closed:'||lower(hex(randomblob(16))) ELSE 'closed' END,NEW.closed_by);
                END;
            """)
            loa_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(loa_applications)")}
            for column in ('review_channel_id','review_message_id','decision_channel_id','decision_message_id','end_cause','ended_at','end_notice_sent_at','duplicate_dm_sent_at','ended_by','end_comment'):
                if column not in loa_columns:
                    self._conn.execute(f"ALTER TABLE loa_applications ADD COLUMN {column} TEXT")
            self._conn.commit()
            self._migrate_loa_repair()

    async def finish_ticket_recreation(self,guild_id,ticket_id,old_channel,new_channel,category_id,actor_id,category_baseline=None):
        """Link a recreated channel and any winner mapping atomically."""
        async with self._lock:
            c=self._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                changed=c.execute("""UPDATE tickets SET channel_id=?,category_id=?,status='open',closed_at=NULL,closed_by=NULL,closed_actor_id=NULL,close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL,reopened_by=?,reopened_at=?,reopened_manager_only=1,staff_id=NULL,claim_by=NULL,claim_at=NULL,claim_reason=NULL,claim_snapshot=NULL,last_activity_at=?,inactivity_reminded_at=NULL WHERE guild_id=? AND id=? AND channel_id=? AND status='closed'""",(str(new_channel),str(category_id),str(actor_id),now_iso(),now_epoch(),str(guild_id),int(ticket_id),str(old_channel))).rowcount
                if changed!=1:raise RuntimeError('Ticket changed before recreation could be committed')
                c.execute("""UPDATE winner_deadline_archive_jobs SET state='cancelled',last_error='Ticket recreated',updated_at=?
                    WHERE guild_id=? AND ticket_id=? AND state NOT IN ('complete','resolved','cancelled')""",(now_epoch(),str(guild_id),int(ticket_id)))
                jobs=c.execute('SELECT j.giveaway_id,j.winner_id,g.winner_tickets FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id WHERE g.guild_id=? AND j.channel_id=?',(str(guild_id),str(old_channel))).fetchall()
                for job in jobs:
                    mapping=json.loads(job['winner_tickets'] or '{}');entry=mapping.get(str(job['winner_id']))
                    if entry and str(entry.get('channel_id'))==str(old_channel):
                        entry['channel_id']=str(new_channel);entry['message_id']=None
                        c.execute('UPDATE giveaways SET winner_tickets=? WHERE id=?',(json.dumps(mapping),job['giveaway_id']))
                    c.execute("UPDATE winner_ticket_jobs SET channel_id=?,updated_at=? WHERE giveaway_id=? AND winner_id=?",(str(new_channel),now_iso(),job['giveaway_id'],job['winner_id']))
                job=c.execute('SELECT * FROM ticket_recreate_jobs WHERE ticket_id=? AND guild_id=? AND previous_channel_id=?',(int(ticket_id),str(guild_id),str(old_channel))).fetchone()
                managed=c.execute('SELECT * FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=? AND channel_id=? AND state=\'ready\'',(int(ticket_id),str(guild_id),str(old_channel))).fetchone()
                if (job and job['state']=='creating' and job['marker'] and job['category_snapshot']
                    and job['category_snapshot_category_id']==str(category_id) and managed):
                    from core.category_refresh import dump
                    baseline=dump(job['category_snapshot'])
                    c.execute("""UPDATE ticket_category_refresh SET channel_id=?,category_id=?,baseline=?,state='ready',pending_baseline=NULL,
                        pending_before=NULL,pending_after=NULL,pending_claim_snapshot=NULL,pending_staff_id=NULL,pending_claim_before=NULL,
                        last_error=NULL,updated_at=? WHERE ticket_id=? AND guild_id=? AND channel_id=? AND state='ready'""",
                        (str(new_channel),str(category_id),baseline,now_epoch(),int(ticket_id),str(guild_id),str(old_channel)))
                else:
                    # Never enroll legacy or ambiguous recoveries; the snapshot
                    # must have been durably saved before the create request.
                    c.execute('DELETE FROM ticket_category_refresh WHERE ticket_id=?',(int(ticket_id),))
                c.execute("UPDATE ticket_recreate_jobs SET state='done',channel_id=?,updated_at=? WHERE ticket_id=? AND guild_id=?",(str(new_channel),now_iso(),int(ticket_id),str(guild_id)))
                c.commit()
            except Exception:
                c.rollback();raise

    async def ticket_action_stats(self, guild_id, ticket_id, action):
        async with self._lock:
            event = self._conn.execute("SELECT * FROM ticket_action_events WHERE guild_id=? AND ticket_id=? AND (action=? OR (?='closed' AND action LIKE 'closed:%')) ORDER BY seq DESC LIMIT 1", (str(guild_id),int(ticket_id),action,action)).fetchone()
            if event is None:
                return None
            boundary = self._conn.execute('SELECT COALESCE(MAX(boundary),0) FROM ticket_action_resets WHERE guild_id=? AND boundary<?', (str(guild_id),event['seq'])).fetchone()[0]
            counts = self._conn.execute('SELECT COALESCE(SUM(delta),0) AS total, SUM(CASE WHEN seq>? THEN delta ELSE 0 END) AS weekly FROM ticket_action_events WHERE guild_id=? AND actor_id=? AND seq<=?', (boundary,str(guild_id),event['actor_id'],event['seq'])).fetchone()
            return {'actor_id':event['actor_id'], 'total':counts['total'], 'weekly':counts['weekly'] or 0}

    async def reset_staff_weekly(self, guild_id: str):
        # Serialize with ticket/giveaway commits: reset establishes one exact baseline.
        async with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute("DELETE FROM staff_weekly_baseline WHERE guild_id=?", (str(guild_id),))
                self._conn.execute("""INSERT INTO staff_weekly_baseline(guild_id,user_id,tickets,giveaways)
                    SELECT guild_id,user_id,SUM(tickets),SUM(giveaways) FROM (
                      SELECT guild_id,closed_by AS user_id,COUNT(*) AS tickets,0 AS giveaways FROM tickets
                      WHERE guild_id=? AND status='closed' AND is_test=0 AND closed_by IS NOT NULL AND closed_by!=creator_id GROUP BY guild_id,closed_by
                      UNION ALL SELECT guild_id,host_id,0,COUNT(*) FROM giveaways WHERE guild_id=? AND host_id IS NOT NULL GROUP BY guild_id,host_id
                    ) GROUP BY guild_id,user_id""", (str(guild_id),str(guild_id)))
                self._conn.execute("UPDATE staff_adjustments SET tickets_weekly=0,giveaways_weekly=0 WHERE guild_id=?", (str(guild_id),))
                boundary = self._conn.execute('SELECT COALESCE(MAX(seq),0) FROM ticket_action_events WHERE guild_id=?',(str(guild_id),)).fetchone()[0]
                self._conn.execute('INSERT INTO ticket_action_resets(guild_id,boundary) VALUES (?,?)',(str(guild_id),boundary))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _staff_activity_unlocked(self, guild_id, bot_id):
        rows = self._conn.execute("""SELECT totals.user_id, totals.tickets AS total_tickets, totals.giveaways AS total_giveaways,
                   MAX(0,totals.tickets-COALESCE(b.tickets,0)) AS weekly_tickets,
                   MAX(0,totals.giveaways-COALESCE(b.giveaways,0)) AS weekly_giveaways
                FROM (SELECT user_id, SUM(tickets) AS tickets, SUM(giveaways) AS giveaways FROM (
                    SELECT closed_by AS user_id, COUNT(*) AS tickets, 0 AS giveaways FROM tickets
                    WHERE guild_id=? AND status='closed' AND is_test=0 AND closed_by IS NOT NULL AND closed_by!=creator_id GROUP BY closed_by
                    UNION ALL SELECT host_id,0,COUNT(*) FROM giveaways WHERE guild_id=? AND host_id IS NOT NULL GROUP BY host_id
                ) GROUP BY user_id) totals LEFT JOIN staff_weekly_baseline b ON b.guild_id=? AND b.user_id=totals.user_id
                WHERE totals.user_id != ?""", (guild_id,guild_id,guild_id,bot_id)).fetchall()
        result = {r['user_id']:dict(r) for r in rows}
        for a in self._conn.execute("SELECT * FROM staff_adjustments WHERE guild_id=? AND user_id!=?", (guild_id,bot_id)):
            row = result.setdefault(a['user_id'], dict(user_id=a['user_id'],total_tickets=0,weekly_tickets=0,total_giveaways=0,weekly_giveaways=0))
            for kind in ('tickets','giveaways'):
                row['total_'+kind] = row['total_'+kind]+a[kind+'_total']
                row['weekly_'+kind] = row['weekly_'+kind]+a[kind+'_weekly']
        return list(result.values())

    async def staff_activity(self, guild_id: str, bot_id: str):
        async with self._lock:
            return self._staff_activity_unlocked(str(guild_id),str(bot_id))

    async def adjust_staff_activity(self, guild_id, user_id, manager_id, kind, delta, bot_id, *, allow_negative=False, operator_audit_id=None):
        if kind not in ('tickets','giveaways') or not isinstance(delta,int) or not delta or abs(delta)>1000000 or str(user_id)==str(bot_id):
            raise ValueError('Invalid adjustment.')
        gid, uid = str(guild_id),str(user_id)
        async with self._lock:
            try:
                self._conn.execute('BEGIN IMMEDIATE')
                rows=self._staff_activity_unlocked(gid,str(bot_id))
                row=next((r for r in rows if r['user_id']==uid),None)
                totals=[row['total_'+kind],row['weekly_'+kind]] if row else [0,0]
                if kind == 'tickets':
                    boundary=self._conn.execute('SELECT COALESCE(MAX(boundary),0) FROM ticket_action_resets WHERE guild_id=?',(gid,)).fetchone()[0]
                    a=self._conn.execute('SELECT COALESCE(SUM(delta),0),COALESCE(SUM(CASE WHEN seq>? THEN delta ELSE 0 END),0) FROM ticket_action_events WHERE guild_id=? AND actor_id=?',(boundary,gid,uid)).fetchone()
                    totals.extend(a)
                if not allow_negative and any(n+delta<0 for n in totals):
                    raise ValueError('Removal would make a weekly or all-time count negative; no counts were changed.')
                self._conn.execute('INSERT OR IGNORE INTO staff_adjustments(guild_id,user_id) VALUES(?,?)',(gid,uid))
                self._conn.execute(f'UPDATE staff_adjustments SET {kind}_total={kind}_total+?, {kind}_weekly={kind}_weekly+? WHERE guild_id=? AND user_id=?',(delta,delta,gid,uid))
                if kind == 'tickets':
                    seq=self._conn.execute('SELECT COALESCE(MAX(seq),0)+1 FROM ticket_action_events').fetchone()[0]
                    self._conn.execute("INSERT INTO ticket_action_events(guild_id,ticket_id,action,actor_id,delta) VALUES(?,?,'adjustment',?,?)",(gid,-seq,uid,delta))
                self._conn.execute('INSERT INTO staff_adjustment_audit(guild_id,user_id,manager_id,kind,delta,created_at) VALUES(?,?,?,?,?,?)',(gid,uid,str(manager_id),kind,delta,now_iso()))
                if operator_audit_id is not None:
                    audit=self._conn.execute("UPDATE su_audit SET result='completed' WHERE id=? AND operator_id=? AND result='started'",(operator_audit_id,str(manager_id)))
                    if audit.rowcount != 1: raise ValueError('Operator audit record is missing or invalid; adjustment was not applied.')
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    # ------------------------------------------------------------------ #
    def _backup_before_loa_reset(self):
        """Create an online, integrity-checked private backup before deletion.

        Caller holds _lock. This is not a backup of transcripts or .env.
        """
        if self.path == ':memory:':
            raise RuntimeError('Cannot create a durable reset backup for an in-memory database.')
        if self._conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Database integrity check failed; reset aborted.')
        folder=Path(self.path).resolve().parent/'backups'
        folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        import tempfile
        fd,name=tempfile.mkstemp(prefix='bot-before-loa-reset-',suffix='.sqlite3',dir=folder);os.close(fd)
        target=None
        try:
            target=sqlite3.connect(name)
            self._conn.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise RuntimeError('Reset backup failed integrity check.')
        except Exception:
            if target is not None:target.close()
            try:os.unlink(name)
            except OSError:pass
            raise
        else:target.close()
        logging.getLogger('bot.database').info('Pre-reset database backup created: %s',name)
        return name

    async def reset_loa_data(self,guild_id,user_id=None):
        """Back up then delete LOA history and queues, strictly within a guild.

        Effects are retained as retryable cleanup work, never erased prematurely.
        Configuration and posted-message references are not deleted. A SQLite
        transaction makes the data deletion and cleanup preparation atomic.
        """
        gid=str(guild_id);uid=None if user_id is None else str(user_id)
        async with self._lock:
            if self._conn is None:raise RuntimeError('Database not initialized')
            self._backup_before_loa_reset()
            c=self._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                condition='guild_id=?'+(' AND user_id=?' if uid is not None else '')
                args=(gid,uid) if uid is not None else (gid,)
                users=[row[0] for row in c.execute('SELECT user_id FROM loa_applications WHERE '+condition+' UNION SELECT user_id FROM loa_effects WHERE '+condition+' UNION SELECT user_id FROM loa_pending_effects WHERE '+condition,args+args+args)]
                # Establish cleanup for accepted open records even if startup
                # had not yet populated the effect tracking tables.
                source='a.guild_id=?'+(' AND a.user_id=?' if uid is not None else '')
                c.execute("""INSERT OR IGNORE INTO loa_effects(guild_id,user_id,role_id,role_state,nick_state)
                    SELECT DISTINCT a.guild_id,a.user_id,COALESCE(r.role_id,'0'),'owned','owned'
                    FROM loa_applications a LEFT JOIN loa_role_config r ON r.guild_id=a.guild_id
                    WHERE """+source+" AND a.reviewed_at IS NOT NULL AND a.status IN ('approved','extension_requested','cancellation_requested')",args)
                c.execute("""INSERT OR IGNORE INTO loa_pending_effects(guild_id,user_id,role_id,role_state)
                    SELECT DISTINCT a.guild_id,a.user_id,COALESCE(r.role_id,'0'),'owned'
                    FROM loa_applications a LEFT JOIN loa_pending_role_config r ON r.guild_id=a.guild_id
                    WHERE """+source+" AND a.reviewed_at IS NOT NULL AND a.status='extension_requested'",args)
                # Equivalent to the existing ended-record cleanup policy, but
                # durable after those records are deleted.
                c.execute("UPDATE loa_effects SET role_state=CASE WHEN role_state IN ('pending','external','uncertain') THEN 'owned' ELSE role_state END, nick_state=CASE WHEN nick_state IN ('pending','external','uncertain') THEN 'owned' ELSE nick_state END WHERE "+condition,args)
                reminder=c.execute('DELETE FROM loa_reminders WHERE application_id IN (SELECT id FROM loa_applications WHERE '+condition+')',args).rowcount
                outbox=c.execute('DELETE FROM loa_decision_outbox WHERE '+condition,args).rowcount
                apps=c.execute('DELETE FROM loa_applications WHERE '+condition,args).rowcount
                c.commit()
                return {'applications':apps,'reminders':reminder,'outbox':outbox,'users':users}
            except Exception:
                c.rollback();raise

    async def insert_loa_if_available(self, guild_id, user_id, start, end, reason):
        """Atomically prohibit concurrent new open LOA applications per person."""
        async with self._lock:
            try:
                self._conn.execute('BEGIN IMMEDIATE')
                today=datetime.now(timezone.utc).date().isoformat()
                # A worker may not yet have run after midnight or a restart.
                # Expire only this member's ordinary approved/cancellation LOA;
                # pending extensions intentionally remain open for a decision.
                self._conn.execute("UPDATE loa_applications SET status='ended',end_cause='duration',ended_at=?,end_notice_sent_at=NULL WHERE guild_id=? AND user_id=? AND status IN ('approved','cancellation_requested') AND reviewed_at IS NOT NULL AND end_date<?",(now_iso(),str(guild_id),str(user_id),today))
                cur=self._conn.execute("""INSERT INTO loa_applications(guild_id,user_id,start_date,end_date,reason,status,created_at)
                    SELECT ?,?,?,?,?,'pending',? WHERE NOT EXISTS
                    (SELECT 1 FROM loa_applications WHERE guild_id=? AND user_id=? AND """+OPEN_SQL+")",
                    (str(guild_id),str(user_id),start,end,reason,now_iso(),str(guild_id),str(user_id)))
                self._conn.commit()
                return cur.lastrowid if cur.rowcount else None
            except Exception:
                self._conn.rollback();raise

    async def create_managed_ticket(self, guild_id, channel_id, ticket_type, creator_id, category_id, subject, baseline):
        """Atomically enroll a newly-created ticket; never backfill old channels."""
        from core.category_refresh import dump
        baseline=dump(baseline)
        async with self._lock:
            c=self._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                tid=c.execute("""INSERT INTO tickets(guild_id,channel_id,ticket_type,creator_id,category_id,subject,status,created_at)
                    VALUES(?,?,?,?,?,?,'open',?)""",(str(guild_id),str(channel_id),ticket_type,str(creator_id),str(category_id),subject,now_iso())).lastrowid
                c.execute("INSERT INTO ticket_category_refresh(ticket_id,guild_id,channel_id,category_id,baseline,updated_at) VALUES(?,?,?,?,?,?)",(tid,str(guild_id),str(channel_id),str(category_id),baseline,now_epoch()))
                c.commit();return tid
            except Exception:c.rollback();raise

    async def create_ticket_handover_event(self, guild_id, ticket_id, channel_id, target_category_id, actor_id, reason, info, *, before_overwrites, desired_overwrites, target_baseline):
        """Persist handover intent and expected Discord snapshots before any API mutation."""
        from core.category_refresh import dump
        before_overwrites = dump(before_overwrites)
        desired_overwrites = dump(desired_overwrites)
        target_baseline = dump(target_baseline)
        gid, cid = str(guild_id), str(channel_id)
        async with self._lock:
            c = self._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                ticket = c.execute('''SELECT status,ticket_type,category_id,is_test,reopened_manager_only,claim_by
                    FROM tickets WHERE id=? AND guild_id=? AND channel_id=?''',
                    (int(ticket_id), gid, cid)).fetchone()
                if not ticket or ticket['status'] != 'open':
                    raise ValueError('Only an open, registered ticket can be handed over.')
                if ticket['ticket_type'] != 'general' or bool(ticket['is_test']) or bool(ticket['reopened_manager_only']):
                    raise ValueError('Only ordinary, live support tickets can be handed over.')
                source = ticket['category_id']
                if source is not None and str(source) == str(target_category_id):
                    raise ValueError('The ticket is already in that category.')
                pending = c.execute("""SELECT id FROM ticket_handover_history
                    WHERE guild_id=? AND ticket_id=? AND state IN ('prepared','uncertain','moved','notice_uncertain') ORDER BY id DESC LIMIT 1""",
                    (gid, int(ticket_id))).fetchone()
                if pending:
                    raise ValueError(f'Handover #{pending["id"]} has an uncertain result; a manager must inspect it before another handover.')
                stamp = now_iso()
                handover_id = c.execute('''INSERT INTO ticket_handover_history
                    (guild_id,ticket_id,channel_id,source_category_id,target_category_id,actor_id,previous_claim_id,reason,info,
                     before_overwrites,desired_overwrites,target_baseline,state,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'prepared',?,?)''',
                    (gid, int(ticket_id), cid, str(source) if source is not None else None,
                     str(target_category_id), str(actor_id), ticket['claim_by'], str(reason), str(info),
                     before_overwrites, desired_overwrites, target_baseline, stamp, stamp)).lastrowid
                c.commit()
                return handover_id
            except Exception:
                c.rollback()
                raise

    async def complete_ticket_handover(self, handover_id, *, category_id, category_baseline, observed_channel):
        """Atomically update ticket ownership metadata after Discord state is verified."""
        from core.category_refresh import dump
        baseline = dump(category_baseline)
        observed_channel = dump(observed_channel)
        async with self._lock:
            c = self._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                handover = c.execute('SELECT * FROM ticket_handover_history WHERE id=?', (int(handover_id),)).fetchone()
                if not handover or handover['state'] not in ('prepared','uncertain'):
                    raise ValueError('Handover intent is no longer awaiting move confirmation.')
                ticket = c.execute('''SELECT status,category_id FROM tickets
                    WHERE id=? AND guild_id=? AND channel_id=?''',
                    (handover['ticket_id'], handover['guild_id'], handover['channel_id'])).fetchone()
                if not ticket or (str(ticket['category_id']) if ticket['category_id'] is not None else None) != handover['source_category_id']:
                    raise ValueError('Ticket category changed before the handover was recorded; manager review is required.')
                c.execute('''UPDATE tickets SET category_id=?,staff_id=NULL,claim_by=NULL,claim_at=NULL,claim_reason=NULL,claim_snapshot=NULL
                    WHERE id=? AND guild_id=?''',
                    (str(category_id), handover['ticket_id'], handover['guild_id']))
                registry = c.execute('SELECT * FROM ticket_category_refresh WHERE ticket_id=? AND guild_id=?',
                                     (handover['ticket_id'], handover['guild_id'])).fetchone()
                if registry:
                    if registry['state'] != 'ready':
                        raise ValueError('The managed permission registry changed during handover; manager review is required.')
                    c.execute('''UPDATE ticket_category_refresh SET category_id=?,baseline=?,updated_at=?,last_error=NULL
                        WHERE ticket_id=? AND guild_id=? AND state='ready' ''',
                        (str(category_id), baseline, now_epoch(), handover['ticket_id'], handover['guild_id']))
                    c.execute('''INSERT INTO ticket_category_refresh_audit
                        (ticket_id,guild_id,actor_id,action,occurred_at,old_state,old_error,old_baseline,
                         pending_baseline,pending_before,pending_after,pending_staff_id,pending_claim_before,pending_claim_after,
                         observed_category,observed_channel)
                        VALUES(?,?,?,'handover',?,'ready',?,?,NULL,NULL,NULL,NULL,NULL,NULL,?,?)''',
                        (handover['ticket_id'], handover['guild_id'], handover['actor_id'], now_epoch(),
                         registry['last_error'], registry['baseline'], str(category_id), observed_channel))
                stamp = now_iso()
                c.execute('INSERT INTO ticket_status_history(guild_id,ticket_id,action,actor_id,occurred_at) VALUES(?,?,?,?,?)',
                          (handover['guild_id'], handover['ticket_id'], 'handover', handover['actor_id'], stamp))
                c.execute("UPDATE ticket_handover_history SET state='moved',updated_at=?,error=NULL WHERE id=?", (stamp, int(handover_id)))
                c.commit()
            except Exception:
                c.rollback()
                raise

    async def set_ticket_handover_state(self, handover_id, state, *, message_id=None, error=None):
        allowed = {'failed','uncertain','notice_uncertain','complete'}
        if state not in allowed:
            raise ValueError('Invalid handover state.')
        return await self.execute_changed('''UPDATE ticket_handover_history SET state=?,message_id=COALESCE(?,message_id),
            error=?,updated_at=? WHERE id=?''',
            (state, str(message_id) if message_id is not None else None, str(error)[:500] if error else None, now_iso(), int(handover_id)))

    async def close_ticket_record(self, ticket_id, guild_id, closure_started_at, params, archive_plan=None):
        row=await self.fetchone('SELECT creator_id FROM tickets WHERE id=? AND guild_id=?',(ticket_id,str(guild_id)))
        if not row:return False
        async with self.winner_role_lock(guild_id,row['creator_id']):
            return await self._close_ticket_record_locked(ticket_id,guild_id,closure_started_at,params,archive_plan)

    async def _close_ticket_record_locked(self, ticket_id, guild_id, closure_started_at, params, archive_plan=None):
        """Atomically close a ticket and record its deadline outcome.

        The caller holds that channel's close lock. Its acquisition time, not
        slow transcript/Discord work, determines a normal close's outcome.
        Callers must use a single bot instance; the channel lock is local.
        """
        async with self._lock:
            c=self._conn
            try:
                c.execute('BEGIN IMMEDIATE')
                row=c.execute("SELECT * FROM tickets WHERE id=? AND guild_id=?",(ticket_id,str(guild_id))).fetchone()
                if not row or row['status']!='open':
                    c.rollback();return False
                deadline=c.execute("""SELECT * FROM winner_ticket_deadlines WHERE guild_id=? AND ticket_id=?
                    AND state IN ('active','expired') AND closed_at IS NULL""",(str(guild_id),ticket_id)).fetchone()
                if archive_plan is not None and deadline and (deadline['state']=='expired' or deadline['due_at']<=closure_started_at):
                    from core.category_refresh import dump
                    jobs=c.execute("""SELECT g.host_id FROM winner_ticket_jobs j JOIN giveaways g ON g.id=j.giveaway_id
                        WHERE j.channel_id=? AND j.winner_id=? AND j.state='created' AND g.guild_id=?""",(row['channel_id'],row['creator_id'],str(guild_id))).fetchall()
                    if (row['ticket_type']!='winner' or row['is_test'] or row['reopened_manager_only'] or row['channel_id']!=deadline['channel_id']
                        or row['creator_id']!=deadline['winner_id'] or not str(archive_plan['host_id']).isdigit() or len(jobs)!=1
                        or jobs[0]['host_id']!=str(archive_plan['host_id'])):
                        raise ValueError('Archive plan does not match the verified winner deadline')
                    c.execute("""INSERT INTO winner_deadline_archive_jobs(deadline_id,guild_id,ticket_id,channel_id,category_id,ticket_closed_at,
                        before_name,before_topic,before_overwrites,after_name,after_topic,after_overwrites,host_id,state,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?)""",(deadline['id'],str(guild_id),ticket_id,row['channel_id'],archive_plan['category_id'],params[1],
                        archive_plan['before_name'],archive_plan['before_topic'],dump(archive_plan['before_overwrites']),archive_plan['after_name'],archive_plan['after_topic'],
                        dump(archive_plan['after_overwrites']),str(archive_plan['host_id']),now_epoch()))
                c.execute("""UPDATE winner_ticket_deadlines SET
                    last_error=CASE WHEN state='expired' OR due_at<=? THEN 'Archive not yet confirmed' ELSE NULL END,
                    state=CASE WHEN state='expired' OR due_at<=? THEN 'expired' ELSE 'completed' END,
                    closed_at=? WHERE ticket_id=? AND guild_id=? AND state IN ('active','expired') AND closed_at IS NULL""",
                    (closure_started_at,closure_started_at,closure_started_at,ticket_id,str(guild_id)))
                c.execute("""UPDATE winner_ticket_deadlines SET state='cancelled',closed_at=?
                    WHERE ticket_id=? AND guild_id=? AND state IN ('notifying','uncertain') AND closed_at IS NULL""",
                    (closure_started_at,ticket_id,str(guild_id)))
                cur=c.execute("""UPDATE tickets SET status=?, closed_at=?, closed_by=?,
                    transcript_channel_id=?, transcript_message_id=?, transcript_drive_file_id=?,
                    transcript_dm_status=?, close_due_at=NULL, close_request_message_id=NULL,
                    close_requested_by=NULL,closed_actor_id=? WHERE id=? AND guild_id=? AND status='open'""",
                    (*params,ticket_id,str(guild_id)))
                if cur.rowcount!=1:raise RuntimeError('Ticket changed while closing')
                c.commit();return True
            except Exception:
                c.rollback();raise

    async def reopen_ticket_record(self, guild_id, ticket_id, creator_id, actor_id):
        """Serialise an ordinary reopen with role changes for its creator."""
        async with self.winner_role_lock(guild_id,creator_id):
            async with self._lock:
                c=self._conn
                try:
                    c.execute('BEGIN IMMEDIATE')
                    changed=c.execute("""UPDATE tickets SET status='open',closed_at=NULL,closed_by=NULL,
                        close_due_at=NULL,close_request_message_id=NULL,close_requested_by=NULL,closed_actor_id=NULL,
                        reopened_by=?,reopened_at=? WHERE id=? AND guild_id=? AND status='closed'""",
                        (str(actor_id),now_iso(),ticket_id,str(guild_id))).rowcount
                    if changed:
                        c.execute("""UPDATE winner_deadline_archive_jobs SET state='cancelled',last_error='Ticket reopened',updated_at=?
                            WHERE guild_id=? AND ticket_id=? AND state NOT IN ('complete','resolved','cancelled')""",(now_epoch(),str(guild_id),ticket_id))
                    c.commit();return changed
                except Exception:c.rollback();raise

    async def execute(self, sql: str, params: tuple = ()) -> int:
        async with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid

    async def execute_changed(self, sql: str, params: tuple = ()) -> int:
        async with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.rowcount

    async def fetchone(self, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        async with self._lock:
            return self._conn.execute(sql, params).fetchone()

    async def fetchall(self, sql: str, params: tuple = ()) -> list:
        async with self._lock:
            return self._conn.execute(sql, params).fetchall()

    async def update_participant(self, giveaway_id: int, user_id: str, entering: bool) -> bool:
        """Read-modify-write a participant list under the connection lock."""
        async with self._lock:
            row = self._conn.execute("SELECT status, participants, ends_at_epoch FROM giveaways WHERE id = ?", (giveaway_id,)).fetchone()
            if not row or row["status"] != "active" or (row["ends_at_epoch"] and row["ends_at_epoch"] <= now_epoch()):
                return False
            values = json.loads(row["participants"] or "[]")
            if entering and user_id not in values:
                values.append(user_id)
            elif not entering and user_id in values:
                values.remove(user_id)
            else:
                return False
            self._conn.execute("UPDATE giveaways SET participants = ? WHERE id = ?", (json.dumps(values), giveaway_id))
            self._conn.commit()
            return True

    async def reserve_winner_job(self, giveaway_id: int, winner_id: str) -> bool:
        async with self._lock:
            cur = self._conn.execute("INSERT OR IGNORE INTO winner_ticket_jobs (giveaway_id,winner_id,state,updated_at) VALUES (?,?,?,?)", (giveaway_id,winner_id,"creating",now_iso()))
            self._conn.commit()
            return cur.rowcount == 1

    async def register_winner_channel(self, gw, winner_id: str, channel_id: str, category_id: str | None, claim_snapshot=None):
        async with self.winner_role_lock(gw['guild_id'],winner_id):
            return await self._register_winner_channel_locked(gw,winner_id,channel_id,category_id,claim_snapshot)

    async def _register_winner_channel_locked(self, gw, winner_id: str, channel_id: str, category_id: str | None, claim_snapshot=None):
        """Record a winner channel, ticket and giveaway mapping in one transaction."""
        async with self._lock:
            try:
                row = self._conn.execute("SELECT winner_tickets FROM giveaways WHERE id = ?", (gw['id'],)).fetchone()
                mapping = json.loads(row[0] or '{}')
                mapping[winner_id] = {'channel_id': channel_id, 'message_id': None, 'giveaway_id': int(gw['id'])}
                self._conn.execute("UPDATE giveaways SET winner_tickets=? WHERE id=?", (json.dumps(mapping),gw['id']))
                # A host who is also the winner is the ticket opener and may
                # not be auto-assigned as claimant of their own ticket.
                claimant = str(gw['host_id']) if claim_snapshot is not None and str(gw['host_id']) != str(winner_id) else None
                inserted=self._conn.execute("INSERT OR IGNORE INTO tickets (guild_id,channel_id,ticket_type,creator_id,category_id,subject,status,created_at,staff_id,claim_by,claim_at,claim_reason,claim_snapshot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (str(gw['guild_id']), channel_id, 'winner', winner_id, category_id, f"Giveaway #{gw['id']} winner", 'open', now_iso(), claimant, claimant, now_iso() if claimant else None, 'Automatically claimed by giveaway host' if claimant else None, claim_snapshot)).rowcount
                job=self._conn.execute('SELECT category_snapshot,category_snapshot_category_id FROM winner_ticket_jobs WHERE giveaway_id=? AND winner_id=?',(gw['id'],winner_id)).fetchone()
                # A recovered marker must not opt an already-existing ticket into
                # management, even if the winner job has a saved baseline.
                if inserted == 1 and job and job['category_snapshot'] and job['category_snapshot_category_id']==str(category_id):
                    from core.category_refresh import dump
                    ticket=self._conn.execute('SELECT id FROM tickets WHERE guild_id=? AND channel_id=?',(str(gw['guild_id']),str(channel_id))).fetchone()
                    if ticket:
                        self._conn.execute("INSERT OR IGNORE INTO ticket_category_refresh(ticket_id,guild_id,channel_id,category_id,baseline,updated_at) VALUES(?,?,?,?,?,?)",(ticket['id'],str(gw['guild_id']),str(channel_id),str(category_id),dump(job['category_snapshot']),now_epoch()))
                self._conn.execute("UPDATE winner_ticket_jobs SET state='created',channel_id=?,updated_at=? WHERE giveaway_id=? AND winner_id=?", (channel_id,now_iso(),gw['id'],winner_id))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    async def set_winner_message_id(self, giveaway_id, winner_id, message_id):
        async with self._lock:
            row=self._conn.execute('SELECT winner_tickets FROM giveaways WHERE id=?',(giveaway_id,)).fetchone()
            if not row: return False
            mapping=json.loads(row[0] or '{}')
            entry=mapping.get(str(winner_id))
            if not entry: return False
            entry['message_id']=str(message_id)
            self._conn.execute('UPDATE giveaways SET winner_tickets=? WHERE id=?',(json.dumps(mapping),giveaway_id))
            self._conn.commit()
            return True

    # ------------------------------------------------------------------ #
    # Config helpers
    # ------------------------------------------------------------------ #
    async def get_config(self, guild_id: str) -> dict:
        row = await self.fetchone("SELECT data FROM configs WHERE guild_id = ?", (guild_id,))
        if row is None:
            return {}
        try:
            return json.loads(row["data"])
        except (ValueError, TypeError):
            return {}

    async def set_config(self, guild_id: str, data: dict) -> None:
        await self.execute(
            """INSERT INTO configs (guild_id, data, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET data = excluded.data,
                   updated_at = excluded.updated_at""",
            (guild_id, json.dumps(data), now_iso()),
        )

    # ------------------------------------------------------------------ #
    # Giveaway helpers
    # ------------------------------------------------------------------ #
    async def get_giveaway_by_message(self, message_id: str):
        return await self.fetchone(
            "SELECT * FROM giveaways WHERE message_id = ?", (str(message_id),)
        )

    async def get_giveaway_by_id(self, giveaway_id: int):
        return await self.fetchone(
            "SELECT * FROM giveaways WHERE id = ?", (int(giveaway_id),)
        )
