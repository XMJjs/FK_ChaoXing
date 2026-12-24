import json
import os
import sqlite3
import subprocess
import sys
import hashlib
import secrets
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, url_for

from api import project_info
from api.updates import UpdateError, check_update, download_update, write_json
from api.ai_setup import ANSWER_MODES, DEEPSEEK_SETUP, answer_mode, effective_answer_config, provider_choices
from api.log_redaction import read_log_tail, redact_text
from api.task_result import RESULT_LABELS
from api.timeutil import beijing_now, format_beijing
from .auth import login_required
from .config_service import (list_profiles, load_profile, parse_form, parse_ulearning_form,
                              public_config, save_profile, write_ini)
from .db import active_profile_task, audit, execute, get_db, query_all, query_one, transaction, utcnow
from .scheduler import (ProfileBusyError, _start_scheduled_task, active_window,
                        move_pending_request, parse_windows, reserve_window, roll_pending_requests)
from .task_outcome import finish_task
from .homework import _group_alive, _terminate_process_group, _wait_for_exit
from .update_state import control_dir, last_update, maintenance, managed


dashboard_bp = Blueprint("dashboard", __name__)
FINAL = {"success", "failed", "stopped"}
ACTIVE = {"queued", "running", "stopping"}
UPDATE_DOWNLOAD_LOCK = threading.Lock()
UPDATE_METADATA_LOCK = threading.Lock()
UPDATE_CACHE = (0, None)


def _web_update():
    global UPDATE_CACHE
    with UPDATE_METADATA_LOCK:
        stamp, asset = UPDATE_CACHE
        if time.monotonic() - stamp > 300 or asset is None:
            asset = check_update("web")
            UPDATE_CACHE = (time.monotonic(), asset)
        return asset


def _sync_task(task):
    if task and task["status"] in ACTIVE and task["pid"] and not _group_alive(task["pid"]):
        with transaction() as db:
            finish_task(db, task["id"], "interrupted" if task["status"] == "stopping" else "process_lost")
        task = query_one("SELECT * FROM tasks WHERE id=?", (task["id"],))
    return task


def _owned_task(task_id, allow_admin=False):
    task = query_one("SELECT tasks.*, users.username FROM tasks JOIN users ON users.id=tasks.user_id WHERE tasks.id=?", (task_id,))
    if not task or (task["user_id"] != g.user["id"] and not (allow_admin and g.user["role"] == "admin")):
        abort(404)
    return _sync_task(task)


@dashboard_bp.get("/")
@login_required
def index():
    status = request.args.get("status", "").strip()
    if status not in FINAL | ACTIVE:
        status = ""
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 20
    where = "user_id=?"
    params = [g.user["id"]]
    if status:
        where += " AND status=?"
        params.append(status)
    total = query_one(f"SELECT COUNT(*) AS count FROM tasks WHERE {where}", tuple(params))["count"]
    page_params = [*params, per_page, (page - 1) * per_page]
    tasks = query_all(f"SELECT * FROM tasks WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?", tuple(page_params))
    tasks = [_sync_task(task) for task in tasks]
    stats = query_one(
        "SELECT COUNT(*) AS total,"
        "COUNT(CASE WHEN status IN ('queued','running','stopping') THEN 1 END) AS active,"
        "COUNT(CASE WHEN status='success' THEN 1 END) AS success,"
        "COUNT(CASE WHEN status='failed' THEN 1 END) AS failed,"
        "COUNT(CASE WHEN status='stopped' THEN 1 END) AS stopped "
        "FROM tasks WHERE user_id=?",
        (g.user["id"],),
    )
    return render_template("dashboard.html", tasks=tasks, stats=stats, status=status, page=page,
                           has_next=page * per_page < total, profiles=list_profiles(g.user["id"]))


@dashboard_bp.get("/about")
def about():
    return render_template("about.html", info=project_info)


@dashboard_bp.post("/about/updates")
@login_required
def updates():
    try:
        asset = _web_update()
    except UpdateError as exc:
        return jsonify(error=str(exc)), 502
    return jsonify(tag=asset.tag, build=asset.build, available=asset.available, managed=managed())


@dashboard_bp.get("/about/updates/status")
@login_required
def update_status():
    if not managed():
        return jsonify(state="idle")
    if maintenance():
        from api.updates import read_json
        return jsonify(state="installing", id=read_json(control_dir() / "pending.json").get("id"))
    return jsonify(last_update() or {"state": "idle"})


def _active_runs(db):
    return any(db.execute(f"SELECT 1 FROM {table} WHERE status IN ('queued','running','stopping') LIMIT 1").fetchone()
               for table in ("tasks", "homework_jobs"))


@dashboard_bp.post("/about/updates/install")
@login_required
def install_release():
    if g.user["role"] != "admin" or not managed():
        abort(403)
    if not UPDATE_DOWNLOAD_LOCK.acquire(blocking=False):
        return jsonify(error="另一项更新正在处理。"), 409
    handed_off = False
    try:
        if maintenance():
            return jsonify(error="软件正在更新，请稍候。"), 409
        asset = _web_update()
        if not asset.available or (request.form.get("tag"), request.form.get("build")) != (asset.tag, str(asset.build)):
            return jsonify(error="可用版本已变化，请重新检查。"), 409
        if _active_runs(get_db()):
            return jsonify(error="仍有任务在运行，请等待结束后再更新。"), 409
        folder, receipt = control_dir(), secrets.token_hex(16)
        folder.mkdir(mode=0o700, exist_ok=True)
        write_json(folder / "result.json", {"id": receipt, "state": "downloading"})
        audit("software_update_requested", "release", asset.tag, {"build": asset.build}, g.user["id"])
        thread = threading.Thread(target=_stage_web_update,
                                  args=(current_app._get_current_object(), asset, folder, receipt), daemon=True)
        thread.start()
        handed_off = True
        return jsonify(id=receipt), 202
    except (UpdateError, OSError) as exc:
        current_app.logger.warning("Web update could not be staged: %s", type(exc).__name__)
        return jsonify(error="更新包下载、校验或暂存失败，现有版本未替换。"), 502
    finally:
        if not handed_off:
            UPDATE_DOWNLOAD_LOCK.release()


def _stage_web_update(app, asset, folder, receipt):
    download = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, mode="w+b", delete=False) as output:
            download = Path(output.name)
            download_update(asset, output)
        with app.app_context(), transaction() as db:
            if maintenance() or _active_runs(db):
                raise UpdateError("出现新的运行任务，更新未安装，请稍后重试。")
            download.replace(folder / "release.zip")
            write_json(folder / "pending.json", {**asdict(asset), "id": receipt})
    except Exception as exc:
        app.logger.warning("Web update staging failed: %s", type(exc).__name__)
        try:
            write_json(folder / "result.json", {"id": receipt, "state": "failed",
                       "error": str(exc) if isinstance(exc, UpdateError) else "更新暂存失败，现有版本未替换。"})
        except OSError:
            app.logger.error("Could not write Web update failure receipt")
    finally:
        try:
            if download is not None:
                download.unlink(missing_ok=True)
        finally:
            UPDATE_DOWNLOAD_LOCK.release()


@dashboard_bp.post("/about/updates/download")
@login_required
def download_release():
    if g.user["role"] != "admin":
        abort(403)
    if not UPDATE_DOWNLOAD_LOCK.acquire(blocking=False):
        flash("更新包正在下载，请稍后重试。", "error")
        return redirect(url_for("dashboard.about"))
    output = None
    try:
        asset = check_update("web")
        if not asset.available:
            raise UpdateError("当前已是可用的最新构建。")
        output = tempfile.TemporaryFile(mode="w+b")
        route = download_update(asset, output)
        response = send_file(output, as_attachment=True, download_name=asset.name,
                             mimetype="application/zip", conditional=False)
        response.headers["Content-Length"] = str(asset.size)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Update-Source"] = route
        return response
    except (UpdateError, OSError) as exc:
        if output is not None:
            output.close()
        flash(str(exc) if isinstance(exc, UpdateError) else "无法写入临时下载包。", "error")
        return redirect(url_for("dashboard.about"))
    finally:
        UPDATE_DOWNLOAD_LOCK.release()


@dashboard_bp.route("/settings", methods=("GET", "POST"))
@login_required
def settings():
    profiles = list_profiles(g.user["id"])
    try:
        profile_id = int(request.args.get("profile", request.form.get("profile_id", profiles[0]["id"])))
    except (TypeError, ValueError):
        profile_id = profiles[0]["id"]
    try:
        profile, config = load_profile(g.user["id"], profile_id)
    except ValueError:
        flash("配置不存在", "error")
        profile, config = load_profile(g.user["id"], profiles[0]["id"])
        profile_id = profile["id"]
    if request.method == "POST":
        action = request.form.get("action", "save")
        try:
            if action == "schedule":
                windows = parse_windows(request.form.get("schedule_windows", ""))
                with transaction() as db:
                    previous = db.execute(
                        "SELECT id,windows,enabled FROM task_schedules WHERE user_id=? AND profile_id=?",
                        (g.user["id"], profile_id),
                    ).fetchone()
                    db.execute(
                        "INSERT INTO task_schedules(user_id,profile_id,windows,enabled,updated_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(user_id,profile_id) DO UPDATE SET windows=excluded.windows,"
                        "enabled=excluded.enabled,updated_at=excluded.updated_at",
                        (g.user["id"], profile_id, json.dumps(windows), int(bool(windows)), utcnow()),
                    )
                    pending = previous and db.execute(
                        "SELECT id,schedule_id FROM schedule_runs WHERE schedule_id=? AND queue_state IS NOT NULL",
                        (previous["id"],),
                    ).fetchone()
                    if pending and (json.loads(previous["windows"]) != windows or previous["enabled"] != bool(windows)):
                        if windows:
                            move_pending_request(db, pending, windows, beijing_now())
                        else:
                            db.execute("UPDATE schedule_runs SET queue_state='paused' WHERE id=?", (pending["id"],))
                audit("schedule_updated", "profile", profile_id, {"windows": windows},
                      g.user["id"], request.remote_addr)
                flash("定时运行时段已保存；等待请求已暂停" if pending and not windows else "定时运行时段已保存", "success")
                return redirect(url_for("dashboard.settings", profile=profile_id))
            if action == "create":
                max_profiles = query_one("SELECT max_profiles FROM users WHERE id=?", (g.user["id"],))["max_profiles"]
                if len(profiles) >= max_profiles:
                    raise ValueError(f"已达到管理员设置的配置档案上限：{max_profiles}")
                name = request.form.get("profile_name", "").strip()
                if not name or len(name) > 40:
                    raise ValueError("配置名称需为 1-40 个字符")
                from .config_service import ensure_default_profile, _fernet, DEFAULT_CONFIG
                now = utcnow()
                encrypted = _fernet().encrypt(json.dumps(DEFAULT_CONFIG, ensure_ascii=False).encode())
                with transaction() as db:
                    current = db.execute("SELECT COUNT(*) FROM config_profiles WHERE user_id=? AND is_active=1", (g.user["id"],)).fetchone()[0]
                    if current >= max_profiles:
                        raise ValueError(f"已达到管理员设置的配置档案上限：{max_profiles}")
                    cursor = db.execute("INSERT INTO config_profiles(user_id,name,encrypted_config,created_at,updated_at) VALUES(?,?,?,?,?)",
                                        (g.user["id"], name, encrypted, now, now))
                audit("profile_created", "profile", cursor.lastrowid, {"name": name}, g.user["id"], request.remote_addr)
                flash(f"配置 {name} 已创建", "success")
                return redirect(url_for("dashboard.settings", profile=cursor.lastrowid))
            if action == "delete":
                active = query_one("SELECT id FROM tasks WHERE profile_id=? AND status IN ('queued','running','stopping')", (profile_id,))
                if active:
                    raise ValueError("该配置仍有活动任务，不能删除")
                if len(profiles) <= 1:
                    raise ValueError("至少保留一个配置")
                execute("UPDATE config_profiles SET is_active=0 WHERE id=? AND user_id=?", (profile_id, g.user["id"]))
                audit("profile_deleted", "profile", profile_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
                flash("配置已删除", "success")
                return redirect(url_for("dashboard.settings"))
            if request.form.get("scope") == "ulearning":
                config = parse_ulearning_form(request.form, config)
            else:
                config = parse_form(request.form, config)
            save_profile(g.user["id"], profile_id, config)
            audit("config_updated", "profile", profile_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
            flash("配置已安全保存", "success")
            return redirect(url_for("dashboard.settings", profile=profile_id))
        except sqlite3.IntegrityError:
            flash("配置名称已存在", "error")
        except (ValueError, TypeError) as exc:
            flash(str(exc), "error")
    max_profiles = query_one("SELECT max_profiles FROM users WHERE id=?", (g.user["id"],))["max_profiles"]
    schedule = query_one(
        "SELECT windows,enabled FROM task_schedules WHERE user_id=? AND profile_id=?",
        (g.user["id"], profile_id),
    )
    schedule_windows = "\n".join(
        f"{start}-{end}" for start, end in json.loads(schedule["windows"])
    ) if schedule else ""
    return render_template("settings.html", config=public_config(config), profiles=profiles,
                           profile=profile, max_profiles=max_profiles,
                           schedule_windows=schedule_windows, deepseek=DEEPSEEK_SETUP, answer_modes=ANSWER_MODES,
                           answer_mode=answer_mode(config["tiku"]),
                           bank_choices=provider_choices(config["tiku"], "bank"),
                           custom_choices=provider_choices(config["tiku"], "custom"))


@dashboard_bp.get("/api/profiles/<int:profile_id>/diagnose")
@login_required
def diagnose_profile(profile_id):
    try:
        profile, config = load_profile(g.user["id"], profile_id)
        common = config["common"]
        tiku = effective_answer_config(config["tiku"])
        fixed_deepseek = tiku.get("service_mode") == "deepseek"
        return jsonify({"profile": profile["name"], "checks": {
            "account": bool(common.get("username") and common.get("password")) or bool(common.get("cookies")),
            "cookies": bool(common.get("cookies")),
            "courses": bool(common.get("course_list")),
            "provider": bool(tiku.get("provider")),
            "endpoint": bool(tiku.get("endpoint") or tiku.get("url") or tiku.get("siliconflow_endpoint")),
            "model": bool(tiku.get("model") or tiku.get("siliconflow_model")),
            "api_key": bool(tiku.get("key") if fixed_deepseek else
                            tiku.get("key") or tiku.get("tokens") or tiku.get("siliconflow_key")),
        }})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404


@dashboard_bp.route("/api/courses", methods=("GET", "POST"))
@login_required
def discover_courses():
    try:
        profile_id = request.args.get("profile", request.form.get("profile_id"))
        profile, config = load_profile(g.user["id"], int(profile_id) if profile_id else None)
        if request.method == "POST":
            config = parse_form(request.form, config, account_only=True)
        from .course_service import fetch_courses
        courses = fetch_courses(config)
        return jsonify({"courses": courses})
    except Exception as exc:
        current_app.logger.warning("Course discovery failed: %s", exc)
        return jsonify({"error": str(exc)}), 400


@dashboard_bp.post("/tasks")
@login_required
def start_task():
    try:
        profile_id = int(getattr(g, "retry_profile_id", None) or request.form.get("profile_id") or request.args.get("profile") or 0)
    except ValueError:
        profile_id = 0
    try:
        profile, config = load_profile(g.user["id"], profile_id or None)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("dashboard.settings"))
    try:
        from .config_service import validate_config
        validate_config(config)
    except ValueError as exc:
        flash(f"请先完善配置：{exc}", "error")
        return redirect(url_for("dashboard.settings"))

    user_dir = Path(current_app.config["USER_DATA_DIR"]) / str(g.user["id"])
    user_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_dir = user_dir / "logs"
    log_dir.mkdir(mode=0o700, exist_ok=True)
    snapshot = {"jobs": config["common"]["jobs"], "speed": config["common"]["speed"],
                "video_mode": config["common"]["video_mode"], "courses": config["common"]["course_list"],
                "provider": config["tiku"].get("provider", "")}
    environment_id = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    reservation = None
    with transaction() as db:
        if maintenance():
            flash("软件正在更新，任务没有启动。", "error")
            return redirect(url_for("dashboard.index"))
        if not db.execute(
            "SELECT 1 FROM config_profiles WHERE id=? AND user_id=? AND is_active=1",
            (profile["id"], g.user["id"]),
        ).fetchone():
            flash("配置不存在或已停用", "error")
            return redirect(url_for("dashboard.index"))
        schedule = db.execute(
            "SELECT id,windows FROM task_schedules WHERE user_id=? AND profile_id=? AND enabled=1",
            (g.user["id"], profile["id"]),
        ).fetchone()
        windows = json.loads(schedule["windows"]) if schedule else []
        now = beijing_now()
        if windows:
            roll_pending_requests(db, now, schedule["id"])
            if db.execute(
                "SELECT 1 FROM schedule_runs WHERE schedule_id=? AND queue_state IS NOT NULL",
                (schedule["id"],),
            ).fetchone():
                flash("该配置已在任务队列中，可在队列管理后续启动", "success")
                return redirect(url_for("task_queue.index"))
            reservation = reserve_window(db, schedule["id"], windows, now)
        else:
            task_id, log_path = _create_task(db, profile, snapshot, environment_id, log_dir)
            if task_id is None:
                return redirect(url_for("dashboard.index"))
    if reservation:
        entry_id, window_index, next_start = reservation
        audit(
            "waiting_task_requested", "schedule", schedule["id"],
            {"starts_at": next_start.isoformat(), "window_index": window_index},
            g.user["id"], request.remote_addr,
        )
        if next_start <= now and window_index == active_window(windows, now):
            try:
                task_id = _start_scheduled_task(g.user["id"], profile["id"], entry_id)
            except ProfileBusyError:
                task_id = None
            except Exception:
                current_app.logger.exception("Could not start recurring task for entry %s", entry_id)
                flash("本次启动失败，队列已保留，请查看任务队列", "error")
                return redirect(url_for("task_queue.index"))
            if task_id is not None:
                flash(f"任务 #{task_id} 已启动，队列将继续等待下一时段", "success")
                return redirect(url_for("dashboard.task_detail", task_id=task_id))
        flash(f"已加入任务队列，预计 {next_start:%m-%d %H:%M}（北京时间）起可运行", "success")
        return redirect(url_for("task_queue.index"))
    return _launch_task(task_id, log_path, user_dir, config, environment_id, snapshot)


def _create_task(db, profile, snapshot, environment_id, log_dir):
    busy = active_profile_task(db, profile["id"])
    if busy:
        # 课程任务与作业任务共用同一把「每个配置档案一个活动运行体」的锁
        kind = "作业任务" if busy.get("kind") == "homework" else "任务"
        flash(
            f"配置“{profile['name']}”已有活动{kind} #{busy['id']}，请等待任务结束后再启动",
            "error",
        )
        return None, None
    active = db.execute("SELECT COUNT(*) FROM tasks WHERE user_id=? AND status IN ('queued','running','stopping')", (g.user["id"],)).fetchone()[0]
    max_active = db.execute("SELECT max_active_tasks FROM users WHERE id=?", (g.user["id"],)).fetchone()[0]
    if active >= max_active:
        flash(f"每个用户最多同时运行 {max_active} 个活动任务", "error")
        return None, None
    cursor = db.execute("INSERT INTO tasks(user_id,status,config_snapshot,fingerprint,profile_id,log_path,created_at) VALUES(?,?,?,?,?,?,?)",
                        (g.user["id"], "queued", json.dumps({**snapshot, "profile_id": profile["id"], "profile_name": profile["name"]}, ensure_ascii=False), environment_id, profile["id"], "", utcnow()))
    task_id = cursor.lastrowid
    log_path = log_dir / f"task-{task_id}.log"
    db.execute("UPDATE tasks SET log_path=? WHERE id=?", (str(log_path), task_id))
    return task_id, log_path


def _launch_task(task_id, log_path, user_dir, config, environment_id, snapshot):
    work_dir = user_dir / f"run-{task_id}"
    try:
        work_dir.mkdir(mode=0o700)
        (work_dir / "resource").symlink_to(Path(current_app.config["PROJECT_ROOT"]) / "resource", target_is_directory=True)
        write_ini(config, work_dir / "config.ini")
        (work_dir / "environment.json").write_text(
            json.dumps({"environment_id": environment_id, "task_id": task_id}, ensure_ascii=False),
            encoding="utf-8",
        )
        cookies = config["common"].get("cookies", "").strip()
        if cookies:
            (work_dir / "cookies.txt").write_text(cookies, encoding="utf-8")
            (work_dir / "cookies.txt").chmod(0o600)
        runner = Path(current_app.root_path).parent / "webapp" / "task_runner.py"
        process = subprocess.Popen(
            [sys.executable, str(runner), str(task_id), current_app.config["DATABASE"], current_app.config["PROJECT_ROOT"], str(work_dir), str(log_path)],
            cwd=current_app.config["PROJECT_ROOT"], start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
            env={**os.environ, "TZ": "Asia/Shanghai",
                 "CHAOXING_USER_AGENT": config["common"].get("user_agent", "").strip()},
        )
    except Exception:
        with transaction() as db:
            finish_task(db, task_id, "launch_failed")
        flash("任务启动失败，请查看系统日志或检查项目权限", "error")
        return redirect(url_for("dashboard.index"))
    execute("UPDATE tasks SET status='running',pid=?,started_at=? WHERE id=? AND status='queued'",
            (process.pid, utcnow(), task_id))
    audit("task_started", "task", task_id, snapshot, g.user["id"], request.remote_addr)
    flash(f"任务 #{task_id} 已启动", "success")
    return redirect(url_for("dashboard.task_detail", task_id=task_id))


@dashboard_bp.post("/tasks/<int:task_id>/retry")
@login_required
def retry_task(task_id):
    task = _owned_task(task_id)
    if task["status"] not in {"failed", "stopped"}:
        flash("只有失败或已停止的任务可以重试", "error")
        return redirect(url_for("dashboard.task_detail", task_id=task_id))
    if not task["profile_id"]:
        flash("旧任务没有绑定配置档案，请从任务总览重新选择配置启动", "error")
        return redirect(url_for("dashboard.task_detail", task_id=task_id))
    flash(f"正在重新启动任务 #{task_id} 的绑定配置", "success")
    g.retry_profile_id = task["profile_id"]
    return start_task()


@dashboard_bp.get("/tasks/<int:task_id>")
@login_required
def task_detail(task_id):
    return render_template("task.html", task=_owned_task(task_id, allow_admin=True))


@dashboard_bp.get("/api/tasks/<int:task_id>")
@login_required
def task_status(task_id):
    task = _owned_task(task_id, allow_admin=True)
    try:
        raw = read_log_tail(task["log_path"])
    except OSError:
        raw = "任务日志尚未产生"
    return jsonify({"id": task["id"], "status": task["status"], "exit_code": task["exit_code"],
                    "started_at": format_beijing(task["started_at"], fallback=None),
                    "finished_at": format_beijing(task["finished_at"], fallback=None),
                    "outcome": task["outcome"], "pending_chapters": task["pending_chapters"],
                    "diagnostic": RESULT_LABELS.get(task["outcome"], ""),
                    "log": raw})


@dashboard_bp.post("/tasks/<int:task_id>/stop")
@login_required
def stop_task(task_id):
    task = _owned_task(task_id, allow_admin=True)
    if request_task_stop(task):
        audit("task_stopped", "task", task_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
        flash(f"任务 #{task_id} 已停止", "success")
    return redirect(url_for("dashboard.task_detail", task_id=task_id))


def request_task_stop(task):
    task_id = task["id"]
    if task["status"] in ACTIVE and task["pid"]:
        cursor = execute("UPDATE tasks SET status='stopping' WHERE id=? AND status IN "
                         "('queued','running','stopping')", (task_id,))
        if not cursor.rowcount:
            return False
        try:
            _terminate_process_group(task["pid"])
        except (OSError, subprocess.SubprocessError):
            current_app.logger.warning("Failed to signal course task %s", task_id)
        if not _wait_for_exit(task["pid"], timeout=3):
            flash("已请求停止，进程尚未退出", "error")
            return False
        with transaction() as db:
            finish_task(db, task_id, "interrupted")
        return True
    if task["status"] == "queued":
        flash("任务正在启动，请稍后再试。", "error")
    return False
