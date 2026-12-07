import json
import os
import secrets
import subprocess
import sys
import threading
import time
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app

from api.timeutil import BEIJING, beijing_now
from api.log_redaction import normalize_log

from .db import active_profile_task, execute, query_all, transaction, utcnow
from .task_outcome import finish_task
from .update_state import maintenance


PENDING_RUNS = (
    " FROM schedule_runs r JOIN task_schedules s ON s.id=r.schedule_id "
    "JOIN users u ON u.id=s.user_id JOIN config_profiles p ON p.id=s.profile_id "
    "WHERE r.queue_state IS NOT NULL AND r.task_id IS NULL"
)
AVAILABLE = " AND s.enabled=1 AND u.is_active=1 AND p.is_active=1"


class ProfileBusyError(RuntimeError):
    pass


def _beijing_datetime(now=None):
    local_now = beijing_now() if now is None else now
    if local_now.tzinfo is None:
        local_now = local_now.replace(tzinfo=BEIJING)
    return local_now.astimezone(BEIJING)


def parse_windows(value):
    windows = []
    bounds = []
    for raw in (value or "").replace(",", "\n").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            start, end = [part.strip() for part in raw.split("-", 1)]
            start_time = datetime.strptime(start, "%H:%M").time()
            end_time = datetime.strptime(end, "%H:%M").time()
        except ValueError as exc:
            raise ValueError(f"无效时段：{raw}，请使用 HH:MM-HH:MM") from exc
        if start_time >= end_time:
            raise ValueError(f"时段结束时间必须晚于开始时间：{raw}")
        if any(start_time < old_end and old_start < end_time for old_start, old_end in bounds):
            raise ValueError(f"运行时段不能重叠：{raw}")
        bounds.append((start_time, end_time))
        windows.append([start_time.strftime("%H:%M"), end_time.strftime("%H:%M")])
    if len(windows) > 24:
        raise ValueError("每天最多配置 24 个运行时段")
    return windows


def active_window(windows, now=None):
    local_now = _beijing_datetime(now)
    clock = local_now.strftime("%H:%M")
    for index, (start, end) in enumerate(windows):
        if start <= clock < end:
            return index
    return None


def next_window(windows, now=None):
    """Return the next configured window as (index, Beijing datetime)."""
    local_now = _beijing_datetime(now)
    candidates = []
    for index, (start, _end) in enumerate(windows):
        start_time = datetime.strptime(start, "%H:%M").time()
        candidate = datetime.combine(local_now.date(), start_time, tzinfo=BEIJING)
        if candidate <= local_now:
            candidate += timedelta(days=1)
        candidates.append((candidate, index))
    if not candidates:
        raise ValueError("没有可用的运行时段")
    candidate, index = min(candidates)
    return index, candidate


def reservation_window(row):
    windows = json.loads(row["windows"])
    start, end = windows[row["window_index"]]
    return tuple(
        datetime.fromisoformat(f"{row['run_date']}T{clock}").replace(tzinfo=BEIJING)
        for clock in (start, end)
    )


def next_available_window(db, schedule_id, windows, now, *, include_current=False, ignore_run_id=0):
    now = _beijing_datetime(now)
    index = active_window(windows, now) if include_current else None
    while True:
        if index is None:
            index, start = next_window(windows, now)
        else:
            start = datetime.combine(now.date(), datetime.strptime(windows[index][0], "%H:%M").time(),
                                     tzinfo=BEIJING)
        if not db.execute(
            "SELECT 1 FROM schedule_runs WHERE schedule_id=? AND run_date=? AND window_index=? AND id<>?",
            (schedule_id, start.date().isoformat(), index, ignore_run_id),
        ).fetchone():
            return index, start
        now, index = start, None


def reserve_window(db, schedule_id, windows, now):
    index, start = next_available_window(db, schedule_id, windows, now, include_current=True)
    cursor = db.execute(
        "INSERT INTO schedule_runs(schedule_id,run_date,window_index,queue_state,created_at) "
        "VALUES(?,?,?,'waiting',?)",
        (schedule_id, start.date().isoformat(), index, utcnow()),
    )
    return cursor.lastrowid, index, start


def move_pending_request(db, row, windows, now, *, include_current=False):
    index, start = next_available_window(db, row["schedule_id"], windows, now,
                                         include_current=include_current, ignore_run_id=row["id"])
    db.execute("UPDATE schedule_runs SET run_date=?,window_index=? WHERE id=?",
               (start.date().isoformat(), index, row["id"]))
    return start


def roll_pending_requests(db, now=None, schedule_id=None):
    local_now = _beijing_datetime(now)
    pending = db.execute(
        "SELECT r.*,s.windows" + PENDING_RUNS + AVAILABLE
        + " AND r.queue_state='waiting' AND r.run_date<=?"
        + (" AND r.schedule_id=?" if schedule_id is not None else ""),
        (local_now.date().isoformat(), schedule_id) if schedule_id is not None
        else (local_now.date().isoformat(),),
    ).fetchall()
    for row in pending:
        try:
            _, end = reservation_window(row)
            if local_now >= end:
                move_pending_request(db, row, json.loads(row["windows"]), local_now, include_current=True)
        except (ValueError, TypeError, IndexError, KeyError):
            db.execute("UPDATE schedule_runs SET queue_state='paused' WHERE id=?", (row["id"],))


def _start_scheduled_task(user_id, profile_id, reservation_id, now=None):
    from .config_service import load_profile, validate_config, write_ini

    user_dir = Path(current_app.config["USER_DATA_DIR"]) / str(user_id)
    log_dir = user_dir / "logs"
    with transaction() as db:
        if maintenance():
            return None
        reservation = db.execute(
            "SELECT r.*,s.windows,u.max_active_tasks" + PENDING_RUNS
            + " AND r.id=? AND s.user_id=? AND s.profile_id=? AND r.queue_state='waiting' "
            + AVAILABLE,
            (reservation_id, user_id, profile_id),
        ).fetchone()
        if not reservation:
            return None
        start, end = reservation_window(reservation)
        local_now = _beijing_datetime(now)
        if not start <= local_now < end:
            return None
        busy = active_profile_task(db, profile_id)
        if busy:
            kind = "作业任务" if busy.get("kind") == "homework" else "任务"
            raise ProfileBusyError(f"配置档案已有活动{kind}：#{busy['id']}")
        active = db.execute(
            "SELECT COUNT(*) FROM tasks WHERE user_id=? AND status IN ('queued','running','stopping')",
            (user_id,),
        ).fetchone()[0]
        if active >= reservation["max_active_tasks"]:
            return None
        cursor = db.execute(
            "INSERT INTO tasks(user_id,status,fingerprint,profile_id,log_path,created_at,queue_entry_id) "
            "VALUES(?,?,?,?,?,?,?)",
            (user_id, "queued", secrets.token_hex(32), profile_id, "", utcnow(), reservation_id),
        )
        task_id = cursor.lastrowid
        # Move the subscription and claim its current slot in the same transaction.
        move_pending_request(db, reservation, json.loads(reservation["windows"]), local_now)
        db.execute(
            "INSERT INTO schedule_runs(schedule_id,run_date,window_index,task_id,created_at) "
            "VALUES(?,?,?,?,?)",
            (reservation["schedule_id"], reservation["run_date"], reservation["window_index"], task_id, utcnow()),
        )
        log_path = log_dir / f"task-{task_id}.log"
        db.execute("UPDATE tasks SET log_path=? WHERE id=?", (str(log_path), task_id))

    work_dir = user_dir / f"run-{task_id}"
    try:
        log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        profile, config = load_profile(user_id, profile_id)
        validate_config(config)
        snapshot = {key: config["common"][key] for key in ("jobs", "speed", "video_mode")}
        snapshot.update(courses=config["common"]["course_list"], provider=config["tiku"].get("provider", ""),
                        profile_id=profile_id, profile_name=profile["name"], scheduled_request=True)
        execute("UPDATE tasks SET config_snapshot=? WHERE id=?", (json.dumps(snapshot, ensure_ascii=False), task_id))
        work_dir.mkdir(mode=0o700)
        resource_source = Path(current_app.config["PROJECT_ROOT"]) / "resource"
        try:
            (work_dir / "resource").symlink_to(resource_source, target_is_directory=True)
        except OSError:
            shutil.copytree(resource_source, work_dir / "resource")
        write_ini(config, work_dir / "config.ini")
        (work_dir / "environment.json").write_text(
            json.dumps({"task_id": task_id, "scheduled_request": True}), encoding="utf-8"
        )
        cookies = config["common"].get("cookies", "").strip()
        if cookies:
            cookie_path = work_dir / "cookies.txt"
            cookie_path.write_text(cookies, encoding="utf-8")
            cookie_path.chmod(0o600)
        runner = Path(current_app.root_path).parent / "webapp" / "task_runner.py"
        process = subprocess.Popen(
            [sys.executable, str(runner), str(task_id), current_app.config["DATABASE"],
             current_app.config["PROJECT_ROOT"], str(work_dir), str(log_path)],
            cwd=current_app.config["PROJECT_ROOT"], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True,
            env={**os.environ, "TZ": "Asia/Shanghai",
                 "CHAOXING_USER_AGENT": config["common"].get("user_agent", "").strip()},
        )
    except Exception as exc:
        with transaction() as db:
            finish_task(db, task_id, "launch_failed")
        try:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(normalize_log(f"[{beijing_now().isoformat(timespec='seconds')}] ERROR 启动失败："
                                        f"{type(exc).__name__}: {exc}\n"))
        except OSError:
            pass
        for name in ("config.ini", "cookies.txt"):
            try:
                (work_dir / name).unlink(missing_ok=True)
            except OSError:
                pass
        raise
    execute("UPDATE tasks SET status='running',pid=?,started_at=? WHERE id=? AND status='queued'",
            (process.pid, utcnow(), task_id))
    return task_id


def run_due_schedules(app, now=None):
    from .homework import _group_alive, reap_stopping_jobs

    if maintenance():
        return []
    reap_stopping_jobs()
    local_now = _beijing_datetime(now)
    # Reconcile crashed runners even when nobody is viewing the task page.
    cutoff = (beijing_now() - timedelta(minutes=2)).isoformat(timespec="seconds")
    for task in query_all(
        "SELECT id,pid,status FROM tasks WHERE queue_entry_id IS NOT NULL AND "
        "(status IN ('running','stopping') OR (status='queued' AND julianday(created_at)<julianday(?)))",
        (cutoff,),
    ):
        if not _group_alive(task["pid"]):
            with transaction() as db:
                finish_task(db, task["id"], "interrupted" if task["status"] == "stopping" else "process_lost")
    with transaction() as db:
        roll_pending_requests(db, local_now)
    requests = query_all(
        "SELECT r.*,s.user_id,s.profile_id,s.windows" + PENDING_RUNS + AVAILABLE
        + " AND r.queue_state='waiting' AND r.run_date=? ORDER BY r.id",
        (local_now.date().isoformat(),),
    )
    started = []
    for request in requests:
        try:
            start, end = reservation_window(request)
        except (ValueError, TypeError, IndexError, KeyError):
            continue
        if not start <= local_now < end:
            continue
        try:
            task_id = _start_scheduled_task(
                request["user_id"], request["profile_id"], request["id"], now
            )
        except ProfileBusyError:
            continue
        except Exception:
            app.logger.error("Scheduled task failed to start: queue_entry=%s", request["id"])
            continue
        if task_id is not None:
            started.append(task_id)
    return started


def scheduler_loop(app, interval=30):
    while True:
        try:
            with app.app_context():
                run_due_schedules(app)
        except Exception:
            app.logger.exception("Waiting-task polling failed")
        time.sleep(interval)


def start_scheduler(app):
    if app.testing:
        return None
    thread = threading.Thread(target=scheduler_loop, args=(app,), name="waiting-task-scheduler", daemon=True)
    thread.start()
    return thread
