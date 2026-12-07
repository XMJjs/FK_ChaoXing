"""Persist a run result and its queue impact together."""
from api.timeutil import beijing_now

FAILURE_LIMIT = 3


def finish_task(db, task_id, outcome, exit_code=None, pending=0):
    status = {"completed": "success", "interrupted": "stopped"}.get(outcome, "failed")
    allowed = ("queued", "running", "stopping") if status == "stopped" else ("queued", "running")
    slots = ",".join("?" for _ in allowed)
    row = db.execute(
        "UPDATE tasks SET status=?,outcome=?,exit_code=?,pending_chapters=?,finished_at=? "
        f"WHERE id=? AND status IN ({slots}) RETURNING queue_entry_id",
        (status, outcome, exit_code, pending, beijing_now().isoformat(timespec="seconds"), task_id, *allowed),
    ).fetchone()
    if not row or row[0] is None or status == "stopped":
        return
    if status == "success":
        db.execute(
            "UPDATE schedule_runs SET queue_state='paused',pause_reason='completed',failure_streak=0 "
            "WHERE id=? AND queue_state='waiting'",
            (row[0],),
        )
    else:
        db.execute(
            "UPDATE schedule_runs SET failure_streak=failure_streak+1,"
            "queue_state=CASE WHEN failure_streak+1>=? THEN 'paused' ELSE queue_state END,"
            "pause_reason=CASE WHEN failure_streak+1>=? THEN 'failures' ELSE NULL END "
            "WHERE id=? AND queue_state='waiting'",
            (FAILURE_LIMIT, FAILURE_LIMIT, row[0]),
        )
