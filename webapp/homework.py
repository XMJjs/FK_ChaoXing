# -*- coding: utf-8 -*-
"""作业自动答题 Web 页面与接口（独立页面，与课程任务互不影响）。

页面：``GET /homework``
接口：
- ``POST /homework/jobs``          创建并启动作业任务（list / answer）
- ``GET  /homework/jobs/<id>``     查询任务状态与结果（前端轮询）
- ``GET  /homework/jobs/<id>/log`` 读取任务日志尾部
- ``POST /homework/jobs/<id>/stop`` 终止任务（有 pid 时真正杀进程）

健壮性要点：
- 真正的作业逻辑在 ``homework_cli.py``（与 Windows 单人助手同一入口），
  Web 只负责：写配置、起子进程、轮询状态；
- **并发用数据库唯一索引兜底**（同一用户至多一条 queued/running），而不是只做
  「先查再插」，避免两个请求同时通过检查；
- 状态流转带终态守卫：``queued -> running`` 用条件更新，终态不可被回写；
- 进程异常退出/机器重启会留下僵尸 running，创建新任务前按超时回收；
- 启动失败或任务结束都会删除工作目录里的配置、Cookie 与结果 JSON。
"""

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from api.project_info import HOMEWORK_NOTICE, SUBMIT_WARNING

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    jsonify,
    render_template,
    request,
)

from .auth import login_required
from .config_service import load_profile, write_ini
from .db import active_profile_run, execute, query_all, query_one, transaction, utcnow

homework_bp = Blueprint("homework", __name__)

VALID_ACTIONS = {"list", "answer"}
# 活动状态：stopping 表示「已请求停止但子进程尚未确认退出」，此时仍占用配置
ACTIVE_STATUSES = ("queued", "running", "stopping")
LOG_TAIL_LIMIT = 200_000
# loguru 的 ANSI 颜色码（\x1b[32m 等），落库/返回给页面之前必须剥掉
_ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# 僵尸任务回收阈值：超过该分钟数仍处于 queued/running/stopping，视为进程已死
STALE_JOB_MINUTES = 30
# 停止时等待子进程退出的上限（秒）：确认退出后才写终态并释放占用。
# 取值较小是为了不把 HTTP 请求拖太久：超时就返回 202，占用继续保持。
STOP_WAIT_SECONDS = 3.0

_SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS homework_jobs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        profile_id  INTEGER,
        action      TEXT NOT NULL,
        params      TEXT NOT NULL DEFAULT '',
        status      TEXT NOT NULL DEFAULT 'queued',
        exit_code   INTEGER,
        pid         INTEGER,
        result_path TEXT NOT NULL DEFAULT '',
        log_path    TEXT NOT NULL DEFAULT '',
        result      TEXT NOT NULL DEFAULT '',
        error       TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL,
        finished_at TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_homework_jobs_user ON homework_jobs(user_id, id DESC)",
]

# 部分唯一索引：同一用户同一时刻只允许一条活动任务（数据库层兜底并发）
_UNIQUE_ACTIVE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_homework_active "
    "ON homework_jobs(user_id) WHERE status IN ('queued','running','stopping')"
)
# 旧库索引只覆盖 queued/running，需要重建才能把 stopping 也纳入互斥
_DROP_ACTIVE_INDEX = "DROP INDEX IF EXISTS uq_homework_active"


def ensure_schema() -> None:
    index = query_one("SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_homework_active'")
    if index and "'stopping'" in index["sql"]:
        return
    with transaction() as db:
        for statement in _SCHEMA_STATEMENTS:
            db.execute(statement)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(homework_jobs)")}
        if "pid" not in columns:
            db.execute("ALTER TABLE homework_jobs ADD COLUMN pid INTEGER")
        _normalize_duplicate_active_rows(db)
        db.execute(_DROP_ACTIVE_INDEX)
        db.execute(_UNIQUE_ACTIVE_INDEX)


def _normalize_duplicate_active_rows(db) -> None:
    """同一用户若有多条活动任务，只保留最新一条，其余标记失败。"""
    rows = db.execute(
        "SELECT user_id, MAX(id) AS keep_id FROM homework_jobs"
        " WHERE status IN ('queued','running','stopping') GROUP BY user_id"
    ).fetchall()
    for row in rows:
        db.execute(
            "UPDATE homework_jobs SET status='failed', error='历史遗留的重复活动任务，已自动回收',"
            " finished_at=? WHERE user_id=? AND status IN ('queued','running','stopping') AND id<>?",
            (utcnow(), row["user_id"], row["keep_id"]),
        )


def _reap_stale_jobs(user_id: int) -> None:
    """回收僵尸任务：超时仍处于活动状态且进程已不在，标记终态并释放占用。

    - ``queued``/``running`` → ``failed``
    - ``stopping``（停止请求已发出但进程迟迟不退出）→ ``stopped``
    """
    rows = query_all(
        "SELECT id, pid, status, created_at FROM homework_jobs"
        " WHERE user_id=? AND status IN ('queued','running','stopping') ORDER BY id DESC",
        (user_id,),
    )
    for row in rows:
        created = str(row["created_at"] or "")
        if row["status"] != "stopping" and not _older_than_minutes(created, STALE_JOB_MINUTES):
            continue
        if _group_alive(row["pid"]):
            continue
        terminal = "stopped" if row["status"] == "stopping" else "failed"
        error = ("已停止" if terminal == "stopped" else "任务超时未结束，已自动回收")
        execute(
            "UPDATE homework_jobs SET status=?, error=?, finished_at=?"
            " WHERE id=? AND status IN ('queued','running','stopping')",
            (terminal, error, utcnow(), row["id"]),
        )
        # 进程被硬杀/机器重启时 runner 的 finally 跑不到，这里补一次凭据清理
        work_dir = (Path(current_app.config["USER_DATA_DIR"]) / str(user_id)
                    / f"homework-{row['id']}")
        _cleanup_work_dir(work_dir)


def reap_stopping_jobs():
    for row in query_all("SELECT DISTINCT user_id FROM homework_jobs WHERE status='stopping'"):
        _reap_stale_jobs(row["user_id"])


def _older_than_minutes(timestamp: str, minutes: int) -> bool:
    from datetime import datetime, timedelta, timezone

    try:
        if timestamp.endswith("Z"):
            moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        else:
            moment = datetime.fromisoformat(timestamp)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - moment > timedelta(minutes=minutes)
    except (TypeError, ValueError):
        return False


def _pid_alive(pid) -> bool:
    if not pid:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        # Windows 上 os.kill(pid, 0) 不具探测语义，用任务列表判断
        try:
            result = subprocess.run(
                ["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                capture_output=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            pid_field = f'"{pid}"'.encode("ascii")
            return any(line.split(b",", 2)[1:2] == [pid_field]
                       for line in result.stdout.splitlines())
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate_process_group(pid) -> None:
    """终止 runner 及其子进程（CLI）。

    runner 用 ``start_new_session=True`` 启动，所以它就是进程组组长；
    POSIX 上必须按**进程组**杀，否则只杀掉 runner、CLI 仍在跑并继续提交。
    """
    if not pid:
        return
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        pass


def _group_alive(pid) -> bool:
    """POSIX 上判断整个进程组是否还有成员（覆盖 runner 的 CLI 孙进程）。"""
    if os.name == "nt" or not pid:
        return _pid_alive(pid)
    try:
        pgid = int(pid)
        if pgid <= 0:
            return False
        try:
            os.waitpid(pgid, os.WNOHANG)
        except ChildProcessError:
            pass
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except (OSError, TypeError, ValueError):
        return True


def _wait_for_exit(pid, timeout: float) -> bool:
    """等待进程（POSIX 上是整个进程组）退出；超时未退出返回 False（调用方保留占用）。"""
    if not _group_alive(pid):
        return True
    deadline = time.monotonic() + max(timeout, 0)
    while time.monotonic() < deadline:
        if not _group_alive(pid):
            return True
        time.sleep(0.2)
    return not _group_alive(pid)


def _cleanup_work_dir(work_dir: Path) -> None:
    """删除工作目录里的配置与 Cookie（任务结束/启动失败都要清理）。"""
    for name in ("config.ini", "cookies.txt", "cache.json", "result.json"):
        try:
            (work_dir / name).unlink(missing_ok=True)
        except OSError:
            pass


def _cli_path(project_root) -> Path:
    """作业 CLI 的绝对路径：Web 起子进程时调它（发布包必须包含该文件）。"""
    return Path(str(project_root)) / "homework_cli.py"


def _user_dir() -> Path:
    path = Path(current_app.config["USER_DATA_DIR"]) / str(g.user["id"])
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _job_for_user(job_id: int):
    job = query_one(
        "SELECT * FROM homework_jobs WHERE id=? AND user_id=?", (job_id, g.user["id"])
    )
    if not job:
        abort(404, "作业任务不存在")
    return job


def _active_job(user_id: int):
    """该用户当前的活动作业任务（stopping 也算活动：停止未完成前不能开新任务）。"""
    return query_one(
        "SELECT id, status FROM homework_jobs WHERE user_id=?"
        " AND status IN ('queued','running','stopping') ORDER BY id DESC LIMIT 1",
        (user_id,),
    )


def _build_extra_args(action: str, form) -> list:
    """把前端参数转成 homework_cli 的参数（白名单，避免任意命令注入）。"""
    extra = []
    if action != "answer":
        return extra

    work_ids = form.getlist("work_id") if hasattr(form, "getlist") else []
    if isinstance(work_ids, str):
        work_ids = [work_ids]
    seen = set()
    for work_id in work_ids:
        text = str(work_id).strip()
        # 只接受 ASCII 数字且限长（str.isdigit() 会放行全角/其他数字体系）
        if not re.fullmatch(r"[0-9]{1,32}", text) or text in seen:
            continue
        seen.add(text)
        extra += ["--work-id", text]

    if str(form.get("dry_run", "")).lower() in ("1", "true", "on"):
        extra.append("--dry-run")
    mode = str(form.get("mode", "")).lower()
    if mode == "submit":
        extra.append("--submit")
    elif mode == "save":
        extra.append("--save-only")
    return extra


@homework_bp.get("/homework")
@login_required
def index():
    ensure_schema()
    _reap_stale_jobs(g.user["id"])
    profiles = query_all(
        "SELECT id,name,is_active,updated_at FROM config_profiles"
        " WHERE user_id=? AND is_active=1 ORDER BY id",
        (g.user["id"],),
    )
    jobs = query_all(
        "SELECT id,action,status,error,created_at,finished_at FROM homework_jobs"
        " WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (g.user["id"],),
    )
    active = _active_job(g.user["id"])
    homework_enabled = False
    try:
        _profile, active_config = load_profile(g.user["id"], None)
        homework_enabled = bool((active_config.get("homework") or {}).get("enabled", True))
    except ValueError:
        homework_enabled = False
    return render_template(
        "homework.html",
        profiles=profiles,
        jobs=jobs,
        active_job_id=active["id"] if active else None,
        homework_enabled=homework_enabled,
        homework_notice=HOMEWORK_NOTICE,
        submit_warning=SUBMIT_WARNING,
    )


@homework_bp.post("/homework/jobs")
@login_required
def create_job():
    ensure_schema()

    action = str(request.form.get("action", "list")).strip().lower()
    if action not in VALID_ACTIONS:
        return jsonify({"ok": False, "error": "不支持的操作"}), 400

    try:
        profile_id = int(request.form.get("profile_id") or 0)
    except (TypeError, ValueError):
        profile_id = 0

    try:
        profile, config = load_profile(g.user["id"], profile_id or None)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    if action == "answer" and not (config.get("homework") or {}).get("enabled", True):
        return jsonify({
            "ok": False,
            "error": "作业答题已在「任务配置 → 作业自动答题」中暂停，请先启用",
        }), 400

    _reap_stale_jobs(g.user["id"])
    # 与课程任务共用「每个配置档案一个活动运行体」的锁：同账号不能一边学习一边答作业
    conflict = active_profile_run(None, profile["id"])
    if conflict and conflict["kind"] == "task":
        return jsonify({
            "ok": False,
            "error": (f"该配置正在运行课程任务 #{conflict['id']}，"
                      "请等待任务结束后再使用作业答题"),
            "task_id": conflict["id"],
        }), 409
    running = _active_job(g.user["id"])
    if running:
        return jsonify({
            "ok": False,
            "error": f"已有作业任务 #{running['id']} 在运行，请等待结束后再试",
            "job_id": running["id"],
        }), 409

    extra_args = _build_extra_args(action, request.form)
    params = {
        "profile_id": profile["id"],
        "mode": str(request.form.get("mode", "")),
        "dry_run": "--dry-run" in extra_args,
        "work_ids": [extra_args[index + 1] for index, item in enumerate(extra_args)
                     if item == "--work-id"],
    }

    user_dir = _user_dir()
    log_dir = user_dir / "logs"
    log_dir.mkdir(mode=0o700, exist_ok=True)

    cli_path = _cli_path(current_app.config["PROJECT_ROOT"])
    if not cli_path.is_file():
        # 打包漏文件时立刻给出可读原因（否则子进程只会报 No such file）
        current_app.logger.error("作业入口缺失：%s", cli_path)
        return jsonify({
            "ok": False,
            "error": f"当前部署缺少作业入口文件 homework_cli.py（{cli_path}），请更新到最新发布包",
        }), 500

    try:
        cursor = execute(
            "INSERT INTO homework_jobs(user_id,profile_id,action,params,status,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (g.user["id"], profile["id"], action,
             json.dumps(params, ensure_ascii=False), "queued", utcnow()),
        )
        job_id = cursor.lastrowid
    except sqlite3.IntegrityError:
        # 唯一索引兜底：并发请求里只有一个能插入成功
        running = _active_job(g.user["id"])
        return jsonify({
            "ok": False,
            "error": "已有作业任务在运行，请等待结束后再试",
            "job_id": running["id"] if running else None,
        }), 409

    # 插入后再核对一次课程任务：两个入口同时发起时，谁后到谁退让（插入与检查不可能
    # 用一个跨表事务串起来，这里用「二次校验 + 回滚」把窗口压到最小）
    late_conflict = active_profile_run(None, profile["id"])
    if late_conflict and late_conflict["kind"] == "task":
        execute(
            "UPDATE homework_jobs SET status='failed', error=?, finished_at=?"
            " WHERE id=? AND status IN ('queued','running')",
            (f"课程任务 #{late_conflict['id']} 同时启动，作业任务已取消", utcnow(), job_id),
        )
        return jsonify({
            "ok": False,
            "error": f"该配置同时启动了课程任务 #{late_conflict['id']}，作业任务已取消",
            "job_id": job_id,
            "task_id": late_conflict["id"],
        }), 409

    work_dir = user_dir / f"homework-{job_id}"
    log_path = log_dir / f"homework-{job_id}.log"
    result_path = work_dir / "result.json"

    try:
        work_dir.mkdir(mode=0o700)
        config_path = work_dir / "config.ini"
        write_ini(config, config_path)
        try:
            config_path.chmod(0o600)
        except OSError:
            pass
        cookies = str(config["common"].get("cookies", "") or "").strip()
        if cookies:
            cookie_path = work_dir / "cookies.txt"
            cookie_path.write_text(cookies, encoding="utf-8")
            try:
                cookie_path.chmod(0o600)
            except OSError:
                pass

        execute(
            "UPDATE homework_jobs SET log_path=?, result_path=? WHERE id=?",
            (str(log_path), str(result_path), job_id),
        )

        runner = Path(current_app.root_path) / "homework_runner.py"
        command = (
            [
                sys.executable, str(runner), str(job_id),
                current_app.config["DATABASE"], current_app.config["PROJECT_ROOT"],
                str(work_dir), str(log_path), action, str(result_path),
            ] + extra_args
        )
        # A stop request must either cancel before spawn or observe the registered PID.
        with transaction() as db:
            status = db.execute("SELECT status FROM homework_jobs WHERE id=?", (job_id,)).fetchone()["status"]
            if status != "queued":
                _cleanup_work_dir(work_dir)
                return jsonify({"ok": False, "error": "作业已取消", "job_id": job_id}), 409
            process = subprocess.Popen(
                command,
                cwd=current_app.config["PROJECT_ROOT"],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                env={
                    **os.environ,
                    "TZ": "Asia/Shanghai",
                    "PYTHONIOENCODING": "utf-8",
                    "CHAOXING_USER_AGENT": str(config["common"].get("user_agent", "") or "").strip(),
                },
            )
            try:
                pid_value = int(process.pid)
            except (TypeError, ValueError):
                pid_value = None
            db.execute("UPDATE homework_jobs SET status='running', pid=? WHERE id=?", (pid_value, job_id))
    except Exception as exc:  # noqa: BLE001 - 启动失败也要把任务标成失败并清理凭据
        current_app.logger.exception("作业任务启动失败 job=%s", job_id)
        _cleanup_work_dir(work_dir)
        execute(
            "UPDATE homework_jobs SET status='failed', error=?, finished_at=?"
            " WHERE id=? AND status IN ('queued','running')",
            (f"启动失败：{type(exc).__name__}", utcnow(), job_id),
        )
        return jsonify({"ok": False, "error": "作业任务启动失败，请查看日志", "job_id": job_id}), 500

    return jsonify({"ok": True, "job_id": job_id}), 202


@homework_bp.get("/homework/jobs/<int:job_id>")
@login_required
def job_status(job_id: int):
    ensure_schema()
    _reap_stale_jobs(g.user["id"])
    job = _job_for_user(job_id)
    payload = {
        "id": job["id"],
        "action": job["action"],
        "status": job["status"],
        "error": job["error"],
        "created_at": job["created_at"],
        "finished_at": job["finished_at"],
        "result": None,
    }
    if job["result"]:
        try:
            payload["result"] = json.loads(job["result"])
        except (ValueError, TypeError):
            payload["result"] = None
    return jsonify(payload)


@homework_bp.get("/homework/jobs/<int:job_id>/log")
@login_required
def job_log(job_id: int):
    ensure_schema()
    job = _job_for_user(job_id)
    path = Path(job["log_path"] or "")
    if not job["log_path"] or not path.exists():
        return jsonify({"ok": True, "log": ""})
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(max(0, path.stat().st_size - LOG_TAIL_LIMIT))
            text = handle.read()
    except OSError:
        text = ""
    # loguru 带 ANSI 颜色码，直接塞进 <pre> 会显示成 [32m…[0m；统一剥掉
    text = _ANSI_PATTERN.sub("", text)
    # 本机绝对路径换成语义化占位，避免把用户目录结构暴露在页面上
    user_dir = str(Path(current_app.config["USER_DATA_DIR"]))
    project_dir = str(current_app.config.get("PROJECT_ROOT", ""))
    for real, placeholder in ((user_dir, "<数据目录>"), (project_dir, "<程序目录>")):
        if real:
            text = text.replace(real, placeholder)
    return jsonify({"ok": True, "log": text})


@homework_bp.post("/homework/jobs/<int:job_id>/stop")
@login_required
def stop_job(job_id: int):
    """请求停止作业任务。

    顺序很重要：先置 ``stopping``（继续占用配置档案）→ 杀**进程组** → 确认退出 →
    才写 ``stopped`` 终态并清理临时文件。子进程未确认退出时保留占用，避免课程
    任务立刻抢同一个账号。
    """
    ensure_schema()
    with transaction() as db:
        job = _job_for_user(job_id)
        if job["status"] not in ACTIVE_STATUSES:
            return jsonify({"ok": False, "error": "任务已结束"}), 409
        db.execute("UPDATE homework_jobs SET status='stopping' WHERE id=?", (job_id,))

    work_dir = Path(current_app.config["USER_DATA_DIR"]) / str(g.user["id"]) / f"homework-{job_id}"
    pid = job["pid"]

    if not _group_alive(pid):
        # 进程本来就不在（未启动/已自行退出）：直接进入终态
        execute(
            "UPDATE homework_jobs SET status='stopped', finished_at=?"
            " WHERE id=? AND status='stopping'",
            (utcnow(), job_id),
        )
        _cleanup_work_dir(work_dir)
        return jsonify({"ok": True, "status": "stopped"})

    _terminate_process_group(pid)
    if not _wait_for_exit(pid, STOP_WAIT_SECONDS):
        current_app.logger.warning(
            "作业任务 %s 的进程 %s 在 %.0fs 内未退出，保持 stopping 占用",
            job_id, pid, STOP_WAIT_SECONDS,
        )
        return jsonify({
            "ok": True,
            "status": "stopping",
            "pending": True,
            "message": "已发送停止信号，作业进程尚未退出；配置占用会保持到进程退出",
        }), 202

    execute(
        "UPDATE homework_jobs SET status='stopped', finished_at=?"
        " WHERE id=? AND status='stopping'",
        (utcnow(), job_id),
    )
    _cleanup_work_dir(work_dir)
    return jsonify({"ok": True, "status": "stopped"})
