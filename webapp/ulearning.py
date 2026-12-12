# -*- coding: utf-8 -*-
"""优学院（uLearning）课件学习 Web 页面与接口。

页面：``GET /ulearning``
接口：
- ``POST /ulearning/jobs``             创建任务（courses / tree / run）
- ``GET  /ulearning/jobs/<id>``        查询状态（前端轮询）
- ``GET  /ulearning/jobs/<id>/log``    读取日志尾部
- ``GET  /ulearning/jobs/<id>/result`` 读取结果体（课件树可能很大，单独取）
- ``POST /ulearning/jobs/<id>/stop``   终止任务

设计要点（与作业答题同一套约束）：
- 真正的优学院逻辑在 ``ulearning/service.py``（与 Windows 单人助手同一入口），
  Web 只负责写配置、起子进程、轮询状态；
- 同一用户同一时刻只允许一条活动任务，靠数据库唯一索引兜底并发；
- 优学院账号与学习通账号互相独立，因此不与课程任务的「每配置档案一把锁」共用；
- 优学院配置只写在任务工作目录，任务结束即删除，不进入用户配置库。
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request

from api.log_redaction import read_log_tail
from .auth import login_required
from .config_service import load_profile, validate_ulearning, write_ini
from .db import execute, query_all, query_one, transaction, utcnow
from .update_state import maintenance

ulearning_bp = Blueprint("ulearning", __name__)

VALID_ACTIONS = {"courses", "tree", "run"}
ACTIVE_STATUSES = ("queued", "running", "stopping")
LOG_TAIL_LIMIT = 200_000
STALE_JOB_MINUTES = 30
STOP_WAIT_SECONDS = 3.0

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS ulearning_jobs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        profile_id  INTEGER,
        action      TEXT NOT NULL,
        params      TEXT NOT NULL DEFAULT '',
        status      TEXT NOT NULL DEFAULT 'queued',
        exit_code   INTEGER,
        pid         INTEGER,
        store_path  TEXT NOT NULL DEFAULT '',
        log_path    TEXT NOT NULL DEFAULT '',
        error       TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL,
        finished_at TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ulearning_jobs_user ON ulearning_jobs(user_id, id DESC)",
)
_UNIQUE_ACTIVE = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_ulearning_active "
    "ON ulearning_jobs(user_id) WHERE status IN ('queued','running','stopping')"
)


def ensure_schema() -> None:
    index = query_one("SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_ulearning_active'")
    if index and "'stopping'" in index["sql"]:
        return
    with transaction() as db:
        for statement in _SCHEMA:
            db.execute(statement)
        rows = db.execute(
            "SELECT user_id, MAX(id) AS keep_id FROM ulearning_jobs"
            " WHERE status IN ('queued','running','stopping') GROUP BY user_id"
        ).fetchall()
        for row in rows:
            db.execute(
                "UPDATE ulearning_jobs SET status='failed', error='历史遗留的重复活动任务，已自动回收',"
                " finished_at=? WHERE user_id=? AND status IN ('queued','running','stopping') AND id<>?",
                (utcnow(), row["user_id"], row["keep_id"]),
            )
        db.execute("DROP INDEX IF EXISTS uq_ulearning_active")
        db.execute(_UNIQUE_ACTIVE)


def _user_dir(user_id=None) -> Path:
    path = Path(current_app.config["USER_DATA_DIR"]) / str(user_id or g.user["id"])
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _cleanup_work_dir(work_dir: Path) -> None:
    """删除工作目录里的优学院配置、Cookie 与结果文件（含明文账号密码）。"""
    for name in ("payload.json", "result.json", "config.ini", "cookies.txt", "cache.json"):
        try:
            (work_dir / name).unlink(missing_ok=True)
        except OSError:
            pass
    data = work_dir / "ucourse_data"
    try:
        if data.is_dir():
            for child in sorted(data.rglob("*"), reverse=True):
                child.unlink() if child.is_file() else child.rmdir()
            data.rmdir()
    except OSError:
        pass


def _reap_stale(user_id: int) -> None:
    """进程已不在的活动任务直接落终态，避免唯一索引把用户永久挡住。"""
    from .homework import _group_alive, _older_than_minutes

    for row in query_all(
        "SELECT id,pid,status,created_at FROM ulearning_jobs"
        " WHERE user_id=? AND status IN ('queued','running','stopping') ORDER BY id DESC",
        (user_id,),
    ):
        if row["status"] != "stopping" and not _older_than_minutes(
            str(row["created_at"] or ""), STALE_JOB_MINUTES
        ):
            continue
        if _group_alive(row["pid"]):
            continue
        terminal = "stopped" if row["status"] == "stopping" else "failed"
        execute(
            "UPDATE ulearning_jobs SET status=?, error=?, finished_at=?"
            " WHERE id=? AND status IN ('queued','running','stopping')",
            (terminal, "已停止" if terminal == "stopped" else "任务超时未结束，已自动回收",
             utcnow(), row["id"]),
        )
        _cleanup_work_dir(_user_dir(user_id) / f"ulearning-{row['id']}")


def _active_job(user_id: int):
    return query_one(
        "SELECT id,status FROM ulearning_jobs WHERE user_id=?"
        " AND status IN ('queued','running','stopping') ORDER BY id DESC LIMIT 1",
        (user_id,),
    )


def _job_for_user(job_id: int):
    job = query_one(
        "SELECT * FROM ulearning_jobs WHERE id=? AND user_id=?", (job_id, g.user["id"])
    )
    if not job:
        abort(404, "优学院任务不存在")
    return job


def _ids(form, key) -> list:
    """只接受 ASCII 数字，去重并限长，避免把任意字符串塞进上报体。"""
    raw = form.getlist(key) if hasattr(form, "getlist") else []
    if isinstance(raw, str):
        raw = [raw]
    seen, result = set(), []
    for item in raw:
        text = str(item).strip()
        if not re.fullmatch(r"[0-9]{1,20}", text) or text in seen:
            continue
        seen.add(text)
        result.append(int(text))
    return result


def _study_payload(form, section) -> dict:
    """把表单里的时长/冷却收成 ulearning 认识的 dict，越界直接报错。"""
    study = {}
    for kind, label in (("document", "文档"), ("question", "题目"), ("content", "纯文本")):
        try:
            low = int(float(form.get(f"{kind}_min", section.get(f"{kind}_min", 180))))
            high = int(float(form.get(f"{kind}_max", section.get(f"{kind}_max", 360))))
        except (TypeError, ValueError):
            raise ValueError(f"{label}时长请填写整数秒") from None
        if low < 0 or high < low or high > 3600:
            raise ValueError(f"{label}时长需满足 0 ≤ 最小值 ≤ 最大值 ≤ 3600")
        study[kind] = {"min": low, "max": high}
    try:
        sleep = float(form.get("sleep", section.get("sleep", 1.0)))
    except (TypeError, ValueError):
        raise ValueError("小节冷却请填写数字秒") from None
    if not 0 <= sleep <= 120:
        raise ValueError("小节冷却需在 0 到 120 秒之间")
    study["sleep"] = sleep
    return study


@ulearning_bp.get("/ulearning")
@login_required
def index():
    ensure_schema()
    _reap_stale(g.user["id"])
    profiles = query_all(
        "SELECT id,name,is_active,updated_at FROM config_profiles"
        " WHERE user_id=? AND is_active=1 ORDER BY id",
        (g.user["id"],),
    )
    jobs = query_all(
        "SELECT id,action,status,error,created_at,finished_at FROM ulearning_jobs"
        " WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (g.user["id"],),
    )
    active = _active_job(g.user["id"])
    section, profile, answer = {}, None, {}
    try:
        profile, config = load_profile(g.user["id"], None)
        section = config.get("ulearning") or {}
        answer = config.get("tiku") or {}
    except ValueError:
        pass
    latest_tree = query_one(
        "SELECT id FROM ulearning_jobs WHERE user_id=? AND action='tree'"
        " AND status='success' ORDER BY id DESC LIMIT 1",
        (g.user["id"],),
    )
    return render_template(
        "ulearning.html",
        profiles=profiles,
        profile=profile,
        jobs=jobs,
        active_job_id=active["id"] if active else None,
        latest_tree_id=latest_tree["id"] if latest_tree else None,
        section=section,
        sites={"ulearning": "优学院主站", "dgut": "东莞理工学院"},
        answer_mode=answer.get("service_mode", ""),
        answer_provider=answer.get("provider", ""),
    )


@ulearning_bp.post("/ulearning/jobs")
@login_required
def create_job():
    ensure_schema()
    action = str(request.form.get("action", "")).strip().lower()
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

    section = config.get("ulearning") or {}
    try:
        validate_ulearning(section, require_credentials=True)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    payload = {
        "site": section.get("site") or "ulearning",
        "username": str(section.get("username", "")).strip(),
        "password": str(section.get("password", "")),
    }
    if action == "run":
        try:
            payload["study"] = _study_payload(request.form, section)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        payload.update(
            courseIds=_ids(request.form, "course_id"),
            textbookIds=_ids(request.form, "textbook_id"),
            sectionIds=_ids(request.form, "section_id"),
            pageIds=_ids(request.form, "page_id"),
            antiDetection=str(request.form.get("anti_detection", "")).lower() in ("1", "true", "on"),
            fullRun=str(request.form.get("full_run", "")).lower() in ("1", "true", "on"),
        )

    _reap_stale(g.user["id"])
    running = _active_job(g.user["id"])
    if running:
        return jsonify({
            "ok": False,
            "error": f"已有优学院任务 #{running['id']} 在运行，请等待结束后再试",
            "job_id": running["id"],
        }), 409

    user_dir = _user_dir()
    log_dir = user_dir / "logs"
    log_dir.mkdir(mode=0o700, exist_ok=True)
    params = {
        "profile_id": profile["id"],
        "courses": payload.get("courseIds") or [],
        "textbooks": payload.get("textbookIds") or [],
        "sections": len(payload.get("sectionIds") or []),
        "pages": len(payload.get("pageIds") or []),
        "anti_detection": bool(payload.get("antiDetection")),
        "full_run": bool(payload.get("fullRun")),
    }
    try:
        with transaction() as db:
            if maintenance():
                return jsonify(ok=False, error="软件正在更新，优学院任务没有启动。"), 503
            cursor = db.execute(
                "INSERT INTO ulearning_jobs(user_id,profile_id,action,params,status,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (g.user["id"], profile["id"], action, json.dumps(params, ensure_ascii=False),
                 "queued", utcnow()),
            )
            job_id = cursor.lastrowid
    except sqlite3.IntegrityError:
        running = _active_job(g.user["id"])
        return jsonify({
            "ok": False,
            "error": "已有优学院任务在运行，请等待结束后再试",
            "job_id": running["id"] if running else None,
        }), 409

    work_dir = user_dir / f"ulearning-{job_id}"
    log_path = log_dir / f"ulearning-{job_id}.log"
    store_path = user_dir / f"ulearning-{job_id}.result.json"
    try:
        work_dir.mkdir(mode=0o700)
        # 只写 [tiku] 段：让缺答案的题目能走 AI 兜底，同时避免把学习通账号密码带进临时目录
        write_ini({"tiku": config["tiku"]}, work_dir / "config.ini")
        (work_dir / "payload.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        execute(
            "UPDATE ulearning_jobs SET log_path=?,store_path=? WHERE id=?",
            (str(log_path), str(store_path), job_id),
        )
        runner = Path(current_app.root_path) / "ulearning_runner.py"
        with transaction() as db:
            status = db.execute(
                "SELECT status FROM ulearning_jobs WHERE id=?", (job_id,)
            ).fetchone()["status"]
            if status != "queued":
                _cleanup_work_dir(work_dir)
                return jsonify({"ok": False, "error": "任务已取消", "job_id": job_id}), 409
            process = subprocess.Popen(
                [sys.executable, str(runner), str(job_id), current_app.config["DATABASE"],
                 current_app.config["PROJECT_ROOT"], str(work_dir), str(log_path), action,
                 str(store_path)],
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
                    "PYTHONPATH": str(current_app.config["PROJECT_ROOT"]),
                },
            )
            try:
                pid_value = int(process.pid)
            except (TypeError, ValueError):
                pid_value = None
            db.execute(
                "UPDATE ulearning_jobs SET status='running', pid=? WHERE id=?", (pid_value, job_id)
            )
    except Exception as exc:  # noqa: BLE001 - 启动失败也要落终态并清理凭据
        current_app.logger.exception("优学院任务启动失败 job=%s", job_id)
        _cleanup_work_dir(work_dir)
        execute(
            "UPDATE ulearning_jobs SET status='failed', error=?, finished_at=?"
            " WHERE id=? AND status IN ('queued','running')",
            (f"启动失败：{type(exc).__name__}", utcnow(), job_id),
        )
        return jsonify({"ok": False, "error": "优学院任务启动失败，请查看日志", "job_id": job_id}), 500
    return jsonify({"ok": True, "job_id": job_id}), 202


@ulearning_bp.get("/ulearning/jobs/<int:job_id>")
@login_required
def job_status(job_id: int):
    ensure_schema()
    _reap_stale(g.user["id"])
    job = _job_for_user(job_id)
    return jsonify({
        "id": job["id"],
        "action": job["action"],
        "status": job["status"],
        "error": job["error"],
        "created_at": job["created_at"],
        "finished_at": job["finished_at"],
    })


@ulearning_bp.get("/ulearning/jobs/<int:job_id>/result")
@login_required
def job_result(job_id: int):
    job = _job_for_user(job_id)
    if job["status"] != "success" or not job["store_path"]:
        return jsonify({"ok": False, "error": "任务尚未成功完成"}), 409
    path = Path(job["store_path"])
    if not path.is_file():
        return jsonify({"ok": False, "error": "结果文件已清理，请重新读取"}), 410
    try:
        return current_app.response_class(
            path.read_text(encoding="utf-8"), mimetype="application/json"
        )
    except OSError:
        return jsonify({"ok": False, "error": "结果读取失败"}), 500


@ulearning_bp.get("/ulearning/jobs/<int:job_id>/log")
@login_required
def job_log(job_id: int):
    job = _job_for_user(job_id)
    path = Path(job["log_path"] or "")
    if not job["log_path"] or not path.exists():
        return jsonify({"ok": True, "log": ""})
    try:
        text = read_log_tail(path, LOG_TAIL_LIMIT)
    except OSError:
        text = ""
    # 本机绝对路径换成语义化占位，避免把目录结构暴露在页面上
    for real, placeholder in (
        (str(Path(current_app.config["USER_DATA_DIR"])), "<数据目录>"),
        (str(current_app.config.get("PROJECT_ROOT", "")), "<程序目录>"),
    ):
        if real:
            text = text.replace(real, placeholder)
    return jsonify({"ok": True, "log": text})


@ulearning_bp.post("/ulearning/jobs/<int:job_id>/stop")
@login_required
def stop_job(job_id: int):
    """先置 stopping 再杀进程组；进程未确认退出时保留占用。"""
    from .homework import _group_alive, _terminate_process_group, _wait_for_exit

    ensure_schema()
    with transaction() as db:
        job = _job_for_user(job_id)
        if job["status"] not in ACTIVE_STATUSES:
            return jsonify({"ok": False, "error": "任务已结束"}), 409
        db.execute("UPDATE ulearning_jobs SET status='stopping' WHERE id=?", (job_id,))
    work_dir = _user_dir() / f"ulearning-{job_id}"
    pid = job["pid"]
    if not _group_alive(pid):
        execute(
            "UPDATE ulearning_jobs SET status='stopped', finished_at=? WHERE id=? AND status='stopping'",
            (utcnow(), job_id),
        )
        _cleanup_work_dir(work_dir)
        return jsonify({"ok": True, "status": "stopped"})
    _terminate_process_group(pid)
    if not _wait_for_exit(pid, STOP_WAIT_SECONDS):
        current_app.logger.warning(
            "优学院任务 %s 的进程 %s 未在 %.0fs 内退出", job_id, pid, STOP_WAIT_SECONDS
        )
        return jsonify({
            "ok": True,
            "status": "stopping",
            "pending": True,
            "message": "已发送停止信号，优学院进程尚未退出",
        }), 202
    execute(
        "UPDATE ulearning_jobs SET status='stopped', finished_at=? WHERE id=? AND status='stopping'",
        (utcnow(), job_id),
    )
    _cleanup_work_dir(work_dir)
    return jsonify({"ok": True, "status": "stopped"})
