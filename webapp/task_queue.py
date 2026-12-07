import json

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from api.timeutil import beijing_now
from .auth import login_required
from .db import audit, query_all, query_one, transaction
from .scheduler import PENDING_RUNS, move_pending_request, reservation_window
from .task_outcome import FAILURE_LIMIT


queue_bp = Blueprint("task_queue", __name__)


def _scope():
    if request.args.get("scope") == "all":
        if g.user["role"] != "admin":
            abort(403)
        return "all", "", ()
    return "mine", " AND s.user_id=?", (g.user["id"],)


def _window(row):
    if not row["enabled"]:
        return None, None
    try:
        return reservation_window(row)
    except (ValueError, TypeError, IndexError, KeyError):
        return None, None


@queue_bp.get("/queue")
@login_required
def index():
    scope, where, params = _scope()
    now = beijing_now()
    try:
        page = max(1, min(1_000_000, int(request.args.get("page", 1))))
    except ValueError:
        page = 1
    per_page = 25
    total = query_one("SELECT COUNT(*) AS count" + PENDING_RUNS + where, params)["count"]
    page = min(page, max(1, (total + per_page - 1) // per_page))
    rows = query_all(
        "SELECT r.*,s.windows,s.enabled,p.name,p.is_active AS profile_active,u.is_active AS user_active,"
        "u.username,u.max_active_tasks,"
        "(SELECT t.id FROM tasks t WHERE t.queue_entry_id=r.id ORDER BY t.id DESC LIMIT 1) AS last_task_id,"
        "(SELECT t.id FROM tasks t WHERE t.profile_id=p.id AND t.status IN ('queued','running','stopping') "
        "ORDER BY t.id LIMIT 1) AS busy_task, "
        "(SELECT COUNT(*) FROM tasks t WHERE t.user_id=u.id AND t.status IN ('queued','running','stopping')) AS active_count"
        + PENDING_RUNS + where
        + " ORDER BY r.queue_state='paused',r.run_date,"
          "CASE WHEN json_valid(s.windows) THEN json_extract(s.windows,'$['||r.window_index||'][0]') END,r.id"
          " LIMIT ? OFFSET ?",
        (*params, per_page, (page - 1) * per_page),
    )
    items = []
    for row in rows:
        start, end = _window(row)
        ready = bool(row["enabled"] and row["profile_active"] and row["user_active"])
        if not row["user_active"] or not row["profile_active"]:
            status = "账号或配置已停用"
        elif not row["enabled"]:
            status = "未设置运行时段"
        elif row["queue_state"] == "paused":
            status = {"completed": "全部完成 · 已停止",
                      "failures": f"连续 {FAILURE_LIMIT} 次未完成 · 已停止"}.get(row["pause_reason"], "已暂停")
        elif end is None or now >= end:
            status = "待自动顺延"
        elif now < start:
            status = "等待时段"
        elif row["busy_task"]:
            status = "等待同配置任务结束"
        elif row["active_count"] >= row["max_active_tasks"]:
            status = "等待活动任务名额"
        else:
            status = "等待启动"
        items.append(dict(row, start=start, end=end, label=status, ready=ready))
    return render_template("task_queue.html", items=items, scope=scope, total=total,
                           page=page, has_next=page * per_page < total)


@queue_bp.post("/queue/<int:entry_id>/<action>")
@login_required
def edit(entry_id, action):
    scope, where, params = _scope()
    if action not in {"pause", "resume", "defer", "cancel"}:
        abort(404)
    with transaction() as db:
        row = db.execute(
            "SELECT r.*,s.windows,s.enabled,s.user_id,p.is_active AS profile_active,u.is_active AS user_active"
            + PENDING_RUNS + where + " AND r.id=?",
            (*params, entry_id),
        ).fetchone()
        if not row:
            # Owners see a useful response when dispatch wins the race.
            owned = db.execute(
                "SELECT 1 FROM schedule_runs r JOIN task_schedules s ON s.id=r.schedule_id "
                "WHERE r.id=?" + where,
                (entry_id, *params),
            ).fetchone()
            if not owned:
                abort(404)
            flash("该请求已不在等待队列，请查看任务记录", "error")
            return redirect(url_for("task_queue.index", scope=scope))
        now = beijing_now()
        start, end = _window(row)
        state = row["queue_state"]
        detail = {"user_id": row["user_id"]}
        if action == "cancel":
            db.execute("DELETE FROM schedule_runs WHERE id=?", (entry_id,))
            message = "已移出队列，后续时段不再启动"
        elif action == "pause" and state == "waiting":
            db.execute("UPDATE schedule_runs SET queue_state='paused' WHERE id=?", (entry_id,))
            message = "等待请求已暂停"
        elif action == "defer" or (action == "resume" and state == "paused"):
            if not (row["enabled"] and row["profile_active"] and row["user_active"]):
                flash("当前配置无法安排运行时段", "error")
                return redirect(url_for("task_queue.index", scope=scope))
            if action == "defer" or end is None or now >= end:
                start = move_pending_request(
                    db, row, json.loads(row["windows"]), max(now, start or now),
                    include_current=action == "resume",
                )
            detail["starts_at"] = start.isoformat()
            if action == "resume":
                db.execute("UPDATE tasks SET queue_entry_id=NULL WHERE queue_entry_id=? "
                           "AND status IN ('queued','running','stopping')", (entry_id,))
                db.execute("UPDATE schedule_runs SET queue_state='waiting',failure_streak=0,pause_reason=NULL "
                           "WHERE id=?", (entry_id,))
            label = "已恢复" if action == "resume" else "已顺延"
            message = f"{label}，运行时段从 {start:%m-%d %H:%M}（北京时间）开始"
        else:
            flash("队列状态已变化，请刷新后重试", "error")
            return redirect(url_for("task_queue.index", scope=scope))
    audit(f"task_queue_{action}", "schedule_run", entry_id, detail, g.user["id"], request.remote_addr)
    flash(message, "success")
    return redirect(url_for("task_queue.index", scope=scope))
