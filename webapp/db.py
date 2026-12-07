import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin','user')),
  is_active INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_login_at TEXT,
  max_profiles INTEGER NOT NULL DEFAULT 1,
  max_active_tasks INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS user_configs (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  encrypted_config BLOB NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS config_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  encrypted_config BLOB NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(user_id, name)
);
CREATE INDEX IF NOT EXISTS idx_profiles_user ON config_profiles(user_id, is_active, id);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','stopping','success','failed','stopped')),
  pid INTEGER,
  exit_code INTEGER,
  config_snapshot TEXT NOT NULL DEFAULT '{}',
  fingerprint TEXT,
  profile_id INTEGER REFERENCES config_profiles(id) ON DELETE SET NULL,
  log_path TEXT NOT NULL,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_user_created ON tasks(user_id, created_at DESC);
CREATE TABLE IF NOT EXISTS task_schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  profile_id INTEGER NOT NULL REFERENCES config_profiles(id) ON DELETE CASCADE,
  windows TEXT NOT NULL DEFAULT '[]',
  enabled INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL,
  UNIQUE(user_id, profile_id)
);
CREATE TABLE IF NOT EXISTS schedule_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  schedule_id INTEGER NOT NULL REFERENCES task_schedules(id) ON DELETE CASCADE,
  run_date TEXT NOT NULL,
  window_index INTEGER NOT NULL,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  queue_state TEXT CHECK(queue_state IN ('waiting','paused')),
  created_at TEXT NOT NULL,
  UNIQUE(schedule_id, run_date, window_index)
);
CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  action TEXT NOT NULL,
  target_type TEXT NOT NULL,
  target_id TEXT,
  detail TEXT NOT NULL DEFAULT '{}',
  ip_address TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
CREATE TABLE IF NOT EXISTS invite_codes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE COLLATE NOCASE,
  role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin','user')),
  max_uses INTEGER NOT NULL DEFAULT 1 CHECK(max_uses >= 1),
  used_count INTEGER NOT NULL DEFAULT 0 CHECK(used_count >= 0),
  expires_at TEXT,
  is_active INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invites_active ON invite_codes(is_active, expires_at);
"""


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db():
    if "db" not in g:
        db = sqlite3.connect(current_app.config["DATABASE"], timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA busy_timeout = 10000")
        g.db = db
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    db.executescript(SCHEMA)
    user_columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
    if "max_profiles" not in user_columns:
        db.execute("ALTER TABLE users ADD COLUMN max_profiles INTEGER NOT NULL DEFAULT 1")
        db.execute("UPDATE users SET max_profiles=1")
    if "max_active_tasks" not in user_columns:
        db.execute("ALTER TABLE users ADD COLUMN max_active_tasks INTEGER NOT NULL DEFAULT 1")
        db.execute("UPDATE users SET max_active_tasks=1")
    # Existing values may have been set by an administrator. Do not reset them on startup.
    task_columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
    if "fingerprint" not in task_columns:
        db.execute("ALTER TABLE tasks ADD COLUMN fingerprint TEXT")
    if "profile_id" not in task_columns:
        db.execute("ALTER TABLE tasks ADD COLUMN profile_id INTEGER")
    for name, definition in (
        ("queue_entry_id", "INTEGER"),
        ("outcome", "TEXT"),
        ("pending_chapters", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in task_columns:
            db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tasks_queue_entry ON tasks(queue_entry_id,id DESC)")
    # Migrate the legacy one-config-per-user record to a named default profile.
    legacy = db.execute("SELECT user_id, encrypted_config, updated_at FROM user_configs").fetchall()
    for user_id, encrypted_config, updated_at in legacy:
        exists = db.execute("SELECT id FROM config_profiles WHERE user_id=? AND name='默认配置'", (user_id,)).fetchone()
        if not exists:
            db.execute("INSERT INTO config_profiles(user_id,name,encrypted_config,created_at,updated_at) VALUES(?,?,?,?,?)",
                       (user_id, "默认配置", encrypted_config, updated_at, updated_at))
    db.execute("UPDATE tasks SET profile_id=(SELECT id FROM config_profiles WHERE config_profiles.user_id=tasks.user_id AND config_profiles.name='默认配置' AND config_profiles.is_active=1 ORDER BY id LIMIT 1) WHERE profile_id IS NULL")
    duplicate_active_profile = db.execute(
        "SELECT profile_id FROM tasks WHERE profile_id IS NOT NULL "
        "AND status IN ('queued','running','stopping') "
        "GROUP BY profile_id HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    if duplicate_active_profile:
        current_app.logger.warning(
            "Profile-level task lock index was not created because active task duplicates already exist"
        )
    else:
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_active_profile "
            "ON tasks(profile_id) WHERE profile_id IS NOT NULL "
            "AND status IN ('queued','running','stopping')"
        )
    # Keep one canonical default profile per user; old duplicates are disabled, never deleted.
    duplicate_defaults = db.execute("SELECT user_id, MIN(id) FROM config_profiles WHERE name='默认配置' GROUP BY user_id HAVING COUNT(*) > 1").fetchall()
    for user_id, keep_id in duplicate_defaults:
        db.execute("UPDATE config_profiles SET is_active=0 WHERE user_id=? AND name='默认配置' AND id<>?", (user_id, keep_id))
    invite_columns = {row[1] for row in db.execute("PRAGMA table_info(invite_codes)")}
    if "code" not in invite_columns:
        db.execute("ALTER TABLE invite_codes ADD COLUMN code TEXT")
    run_columns = {row[1] for row in db.execute("PRAGMA table_info(schedule_runs)")}
    if "queue_state" not in run_columns:
        db.execute("ALTER TABLE schedule_runs ADD COLUMN queue_state TEXT CHECK(queue_state IN ('waiting','paused'))")
        # Old NULL task IDs may also be abandoned claims or deleted tasks. Never run them on upgrade.
        db.execute("""
            UPDATE schedule_runs SET queue_state='paused' WHERE id IN (
                SELECT MAX(r.id) FROM schedule_runs r JOIN task_schedules s ON s.id=r.schedule_id
                WHERE r.task_id IS NULL AND r.run_date >= date('now', '+8 hours')
                AND s.enabled=1 AND EXISTS (
                    SELECT 1 FROM audit_logs a
                    WHERE a.action='waiting_task_requested' AND a.target_type='schedule'
                    AND a.target_id=CAST(r.schedule_id AS TEXT) AND a.actor_user_id=s.user_id
                    AND a.created_at>=r.created_at
                    AND CASE WHEN json_valid(a.detail) THEN
                        substr(json_extract(a.detail,'$.starts_at'),1,10)=r.run_date
                        AND json_extract(a.detail,'$.window_index')=r.window_index
                    ELSE 0 END
                ) GROUP BY r.schedule_id
            )
        """)
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_schedule_pending ON schedule_runs(schedule_id) "
        "WHERE queue_state IS NOT NULL"
    )
    for name, definition in (
        ("failure_streak", "INTEGER NOT NULL DEFAULT 0"),
        ("pause_reason", "TEXT"),
    ):
        if name not in run_columns:
            db.execute(f"ALTER TABLE schedule_runs ADD COLUMN {name} {definition}")
    db.commit()


@contextmanager
def transaction():
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise


def query_one(sql, params=()):
    return get_db().execute(sql, params).fetchone()


def query_all(sql, params=()):
    return get_db().execute(sql, params).fetchall()


def execute(sql, params=()):
    db = get_db()
    cursor = db.execute(sql, params)
    db.commit()
    return cursor


def active_profile_run(db=None, profile_id=None):
    """同一配置档案下只允许一个活动运行体（课程任务 or 作业任务）。

    课程任务写 ``tasks``，作业任务写 ``homework_jobs``；两边共用这一把锁，
    否则同一账号的课程任务与作业任务会并行登录学习通、互相踩会话与限流。
    返回 ``{"kind": "task"|"homework", "id": int, "status": str}`` 或 None。
    """
    if profile_id is None:
        return None
    db = db if db is not None else get_db()
    row = db.execute(
        "SELECT id,status FROM tasks WHERE profile_id=? "
        "AND status IN ('queued','running','stopping') ORDER BY id LIMIT 1",
        (profile_id,),
    ).fetchone()
    if row:
        return {"kind": "task", "id": row["id"], "status": row["status"]}
    try:
        row = db.execute(
            "SELECT id,status FROM homework_jobs WHERE profile_id=? "
            "AND status IN ('queued','running','stopping') ORDER BY id LIMIT 1",
            (profile_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        # 尚未建 homework_jobs（老库/未访问过作业页）时视为无冲突
        return None
    if row:
        return {"kind": "homework", "id": row["id"], "status": row["status"]}
    return None


def active_profile_task(db, profile_id):
    """向后兼容：只关心「是否被占用」的调用方继续用这个名字。"""
    return active_profile_run(db, profile_id)


def audit(action, target_type, target_id=None, detail=None, actor_user_id=None, ip_address=None):
    execute(
        "INSERT INTO audit_logs(actor_user_id,action,target_type,target_id,detail,ip_address,created_at) VALUES(?,?,?,?,?,?,?)",
        (actor_user_id, action, target_type, str(target_id) if target_id is not None else None,
         json.dumps(detail or {}, ensure_ascii=False), ip_address, utcnow()),
    )
