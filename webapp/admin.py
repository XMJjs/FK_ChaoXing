import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import current_app

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from api.timeutil import format_beijing

from .dashboard import request_task_stop
from werkzeug.security import generate_password_hash

from .auth import USERNAME_RE, admin_required, validate_password
from .config_service import ensure_default_profile
from .db import audit, execute, query_all, query_one, utcnow

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _beijing_rows(rows, fields):
    """把数据库中的 UTC 时间字段转换为北京时间后再交给模板。"""
    localized = []
    for row in rows:
        item = dict(row)
        for field in fields:
            if item.get(field):
                item[field] = format_beijing(item[field])
        localized.append(item)
    return localized


@admin_bp.get("/")
@admin_required
def index():
    stats = query_one("SELECT (SELECT COUNT(*) FROM users) users, (SELECT COUNT(*) FROM tasks) tasks, "
                      "(SELECT COUNT(*) FROM tasks WHERE status='running') running, "
                      "(SELECT COUNT(*) FROM tasks WHERE status='failed') failed")
    user_q = request.args.get("user_q", "").strip()
    user_where = ""
    user_params = []
    if user_q:
        user_where = "WHERE users.username LIKE ?"
        user_params.append(f"%{user_q}%")
    for user_row in query_all("SELECT id FROM users"):
        ensure_default_profile(user_row["id"])
    users = _beijing_rows(
        query_all(f"SELECT users.*, COUNT(tasks.id) task_count, users.max_profiles, users.max_active_tasks, (SELECT COUNT(*) FROM config_profiles c WHERE c.user_id=users.id AND c.is_active=1) profile_count, EXISTS(SELECT 1 FROM config_profiles c WHERE c.user_id=users.id AND c.is_active=1) config_exists FROM users LEFT JOIN tasks ON tasks.user_id=users.id {user_where} GROUP BY users.id ORDER BY users.id", tuple(user_params)),
        ("created_at", "last_login_at"),
    )
    task_status = request.args.get("task_status", "").strip()
    task_where = ""
    task_params = []
    if task_status in {"queued", "running", "stopping", "success", "failed", "stopped"}:
        task_where = "WHERE tasks.status=?"
        task_params.append(task_status)
    tasks = _beijing_rows(
        query_all(f"SELECT tasks.*, users.username, COALESCE(config_profiles.name, '旧任务') AS profile_name FROM tasks JOIN users ON users.id=tasks.user_id LEFT JOIN config_profiles ON config_profiles.id=tasks.profile_id {task_where} ORDER BY tasks.id DESC LIMIT 100", tuple(task_params)),
        ("created_at", "started_at", "finished_at"),
    )
    logs = _beijing_rows(
        query_all("SELECT audit_logs.*, users.username actor_name FROM audit_logs LEFT JOIN users ON users.id=audit_logs.actor_user_id ORDER BY audit_logs.id DESC LIMIT 100"),
        ("created_at",),
    )
    invites = _beijing_rows(
        query_all("SELECT invite_codes.*, users.username creator_name FROM invite_codes LEFT JOIN users ON users.id=invite_codes.created_by ORDER BY invite_codes.id DESC LIMIT 100"),
        ("created_at", "expires_at"),
    )
    profiles = _beijing_rows(
        query_all("SELECT p.*, u.username, u.max_active_tasks, (SELECT COUNT(*) FROM tasks t WHERE t.profile_id=p.id) task_count, (SELECT COUNT(*) FROM tasks t WHERE t.profile_id=p.id AND t.status IN ('queued','running','stopping')) active_count, (SELECT COUNT(*) FROM tasks t WHERE t.user_id=p.user_id AND t.status IN ('queued','running','stopping')) user_active_count FROM config_profiles p JOIN users u ON u.id=p.user_id WHERE p.is_active=1 ORDER BY p.id DESC LIMIT 200"),
        ("created_at", "updated_at"),
    )
    return render_template("admin.html", stats=stats, users=users, tasks=tasks, audit_logs=logs,
                           invites=invites, profiles=profiles, task_status=task_status, user_q=user_q,
                           tab=tab if (tab := request.args.get("tab")) in {"users", "profiles", "invites", "tasks", "audit"} else "users")


@admin_bp.post("/users/<int:user_id>/quotas")
@admin_required
def update_quotas(user_id):
    try:
        max_profiles = max(1, int(request.form.get("max_profiles", "1")))
        max_active = max(1, int(request.form.get("max_active_tasks", "1")))
    except ValueError:
        flash("配额格式无效", "error")
        return redirect(url_for("admin.index", tab="users"))
    counts = query_one("SELECT (SELECT COUNT(*) FROM config_profiles WHERE user_id=? AND is_active=1) profiles, (SELECT COUNT(*) FROM tasks WHERE user_id=? AND status IN ('queued','running','stopping')) active", (user_id, user_id))
    if counts["profiles"] > max_profiles or counts["active"] > max_active:
        flash("新配额不能低于当前已使用数量", "error")
    else:
        execute("UPDATE users SET max_profiles=?,max_active_tasks=? WHERE id=?", (max_profiles, max_active, user_id))
        audit("user_quotas_updated", "user", user_id, {"max_profiles": max_profiles, "max_active_tasks": max_active}, g.user["id"], request.remote_addr)
        flash("用户配额已更新", "success")
    return redirect(url_for("admin.index", tab="users"))


@admin_bp.post("/profiles/<int:profile_id>/delete")
@admin_required
def delete_profile(profile_id):
    profile = query_one("SELECT * FROM config_profiles WHERE id=? AND is_active=1", (profile_id,))
    active = query_one("SELECT id FROM tasks WHERE profile_id=? AND status IN ('queued','running','stopping')", (profile_id,))
    remaining = query_one("SELECT COUNT(*) AS count FROM config_profiles WHERE user_id=? AND is_active=1", (profile["user_id"],)) if profile else None
    if not profile:
        flash("配置档案不存在", "error")
    elif active:
        flash("该配置仍有活动任务，不能停用", "error")
    elif remaining["count"] <= 1:
        flash("每个用户至少保留一个活动配置", "error")
    else:
        execute("UPDATE config_profiles SET is_active=0 WHERE id=?", (profile_id,))
        audit("admin_profile_disabled", "profile", profile_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
        flash("配置档案已停用", "success")
    return redirect(url_for("admin.index", tab="profiles"))


def _safe_task_path(raw_path):
    if not raw_path:
        return None
    path = Path(raw_path).resolve()
    root = Path(current_app.config["USER_DATA_DIR"]).resolve()
    if path == root or root not in path.parents:
        return None
    return path


@admin_bp.post("/invitations")
@admin_required
def create_invitation():
    try:
        max_uses = int(request.form.get("max_uses", "1"))
        valid_days = int(request.form.get("valid_days", "7"))
    except ValueError:
        max_uses = valid_days = 0
    if not 1 <= max_uses <= 100 or not 1 <= valid_days <= 365:
        flash("使用次数需为 1-100，有效期需为 1-365 天", "error")
        return redirect(url_for("admin.index", tab="invites"))
    code = secrets.token_urlsafe(18)
    code_hash = hashlib.sha256(code.encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(days=valid_days)).isoformat(timespec="seconds")
    cursor = execute(
        "INSERT INTO invite_codes(code,role,max_uses,expires_at,created_by,created_at) VALUES(?,'user',?,?,?,?)",
        (code_hash, max_uses, expires_at, g.user["id"], utcnow()),
    )
    audit("invite_created", "invite", cursor.lastrowid,
          {"max_uses": max_uses, "expires_at": expires_at}, g.user["id"], request.remote_addr)
    flash(f"邀请码（仅显示一次）：{code}", "success")
    return redirect(url_for("admin.index", tab="invites"))


@admin_bp.post("/invitations/<int:invite_id>/revoke")
@admin_required
def revoke_invitation(invite_id):
    execute("UPDATE invite_codes SET is_active=0 WHERE id=?", (invite_id,))
    audit("invite_revoked", "invite", invite_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
    flash("邀请码已撤销", "success")
    return redirect(url_for("admin.index", tab="invites"))


@admin_bp.post("/tasks/<int:task_id>/stop")
@admin_required
def stop_task(task_id):
    task = query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not task:
        flash("任务不存在", "error")
    elif task["status"] not in {"queued", "running", "stopping"}:
        flash("该任务当前不可停止", "error")
    elif request_task_stop(task):
        audit("admin_task_stopped", "task", task_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
        flash(f"任务 #{task_id} 已停止", "success")
    return redirect(url_for("admin.index", tab="tasks", task_status=request.form.get("task_status", "")))


@admin_bp.post("/tasks/<int:task_id>/clear-log")
@admin_required
def clear_task_log(task_id):
    task = query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not task:
        flash("任务不存在", "error")
    elif task["status"] in {"queued", "running", "stopping"}:
        flash("运行中的任务不能清理日志", "error")
    else:
        log_path = _safe_task_path(task["log_path"])
        if log_path and log_path.is_file():
            log_path.write_text("", encoding="utf-8")
        audit("task_log_cleared", "task", task_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
        flash(f"任务 #{task_id} 日志已清理", "success")
    return redirect(url_for("admin.index", tab="tasks"))


@admin_bp.post("/tasks/<int:task_id>/delete")
@admin_required
def delete_task(task_id):
    task = query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not task:
        flash("任务不存在", "error")
    elif task["status"] in {"queued", "running", "stopping"}:
        flash("请先停止任务再删除", "error")
    else:
        log_path = _safe_task_path(task["log_path"])
        task_dir = log_path.parent.parent if log_path else None
        execute("DELETE FROM tasks WHERE id=?", (task_id,))
        if log_path:
            log_path.unlink(missing_ok=True)
        if task_dir and task_dir.is_dir():
            for child in task_dir.glob(f"run-{task_id}"):
                if child.is_dir():
                    import shutil
                    shutil.rmtree(child, ignore_errors=True)
        audit("task_deleted", "task", task_id, {"user_id": task["user_id"]}, g.user["id"], request.remote_addr)
        flash(f"任务 #{task_id} 已删除", "success")
    return redirect(url_for("admin.index", tab="tasks"))


@admin_bp.post("/logs/cleanup")
@admin_required
def cleanup_logs():
    try:
        days = max(1, min(3650, int(request.form.get("days", "30"))))
    except ValueError:
        days = 30
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    tasks = query_all("SELECT id,log_path FROM tasks WHERE status IN ('success','failed','stopped') AND finished_at<?", (cutoff,))
    cleared = 0
    for task in tasks:
        log_path = _safe_task_path(task["log_path"])
        if log_path and log_path.is_file() and log_path.stat().st_size:
            log_path.write_text("", encoding="utf-8")
            cleared += 1
    audit("logs_bulk_cleared", "task_log", detail={"days": days, "count": cleared},
          actor_user_id=g.user["id"], ip_address=request.remote_addr)
    flash(f"已清理 {cleared} 个历史任务日志", "success")
    return redirect(url_for("admin.index", tab="tasks"))


@admin_bp.post("/users")
@admin_required
def create_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "user")
    error = validate_password(password)
    if not USERNAME_RE.fullmatch(username):
        error = "用户名需为 3-32 位字母、数字、点、下划线或短横线"
    if role not in {"admin", "user"}:
        error = "角色无效"
    if query_one("SELECT id FROM users WHERE username=?", (username,)):
        error = "用户名已存在"
    if error:
        flash(error, "error")
    else:
        cursor = execute("INSERT INTO users(username,password_hash,role,must_change_password,created_at) VALUES(?,?,?,?,?)",
                         (username, generate_password_hash(password), role, 1, utcnow()))
        audit("user_created", "user", cursor.lastrowid, {"username": username, "role": role}, g.user["id"], request.remote_addr)
        flash(f"用户 {username} 已创建", "success")
    return redirect(url_for("admin.index"))


@admin_bp.post("/users/<int:user_id>/toggle")
@admin_required
def toggle_user(user_id):
    user = query_one("SELECT * FROM users WHERE id=?", (user_id,))
    if not user:
        flash("用户不存在", "error")
    elif user_id == g.user["id"]:
        flash("不能禁用当前管理员账号", "error")
    else:
        active = 0 if user["is_active"] else 1
        execute("UPDATE users SET is_active=? WHERE id=?", (active, user_id))
        audit("user_enabled" if active else "user_disabled", "user", user_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
        flash("用户状态已更新", "success")
    return redirect(url_for("admin.index"))


@admin_bp.post("/users/<int:user_id>/reset-password")
@admin_required
def reset_password(user_id):
    user = query_one("SELECT * FROM users WHERE id=?", (user_id,))
    password = request.form.get("password", "")
    error = validate_password(password)
    if not user:
        error = "用户不存在"
    if error:
        flash(error, "error")
    else:
        execute("UPDATE users SET password_hash=?,must_change_password=1 WHERE id=?", (generate_password_hash(password), user_id))
        audit("password_reset", "user", user_id, actor_user_id=g.user["id"], ip_address=request.remote_addr)
        flash(f"{user['username']} 的密码已重置", "success")
    return redirect(url_for("admin.index"))
