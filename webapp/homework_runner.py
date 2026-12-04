"""作业任务后台执行器。

由 ``webapp/homework.py`` 以子进程方式拉起：

    python webapp/homework_runner.py <job_id> <db_path> <project_root> <work_dir> <log_path> <action> <result_path> [--work-id X ...| --dry-run | --submit]

做的事：
1. 调用 ``homework_cli.py``（列表 / 作答），stdout/stderr 落日志；
2. 把结果 JSON 摘要写回 ``homework_jobs`` 表；
3. 结束后删除工作目录里的配置与 Cookie 等敏感文件。
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api.timeutil import beijing_now  # noqa: E402

os.environ["TZ"] = "Asia/Shanghai"
if hasattr(time, "tzset"):  # pragma: no cover - 仅 Linux 生效
    time.tzset()

MAX_RESULT_ITEMS = 200
MAX_RESULT_ROWS = 50


def now() -> str:
    """统一用 UTC 落库（与 webapp.db.utcnow 一致），展示层再转北京时间。"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log_stamp() -> str:
    """日志前缀用北京时间（人是读日志的），数据库仍存 UTC。"""
    return beijing_now().isoformat(timespec="seconds")


def update_job(db_path, job_id, status, exit_code=None, result="", error=""):
    with sqlite3.connect(db_path, timeout=10) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            "UPDATE homework_jobs SET status=?, exit_code=?, finished_at=?, result=?, error=? "
            "WHERE id=? AND status IN ('queued','running')",
            (status, exit_code, now(), result, error[:2000], job_id),
        )
        db.commit()


def _read_result(result_path: Path) -> str:
    try:
        return result_path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _shape(payload: dict) -> dict:
    """裁剪成前端够用且**始终是合法 JSON** 的体积（按条数裁，不按字符截断）。"""
    summary = {
        "ok": bool(payload.get("ok")),
        "action": payload.get("action", ""),
        "total": payload.get("total", payload.get("total_works", 0)),
        "succeeded": payload.get("succeeded", 0),
        "saved_only": payload.get("saved_only", 0),
        "failed": payload.get("failed", 0),
        "error": payload.get("error", ""),
        "courses": (payload.get("courses") or [])[:MAX_RESULT_ROWS],
        "items": (payload.get("items") or [])[:MAX_RESULT_ITEMS],
        "results": (payload.get("results") or [])[:MAX_RESULT_ROWS],
        "truncated": False,
    }
    if len(payload.get("items") or []) > MAX_RESULT_ITEMS or \
            len(payload.get("results") or []) > MAX_RESULT_ROWS:
        summary["truncated"] = True
    return summary


def _summarize(payload_text: str) -> str:
    """把 CLI 输出压成摘要（合法 JSON）；解析失败返回空串。"""
    try:
        payload = json.loads(payload_text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    return json.dumps(_shape(payload), ensure_ascii=False)


def main():
    if len(sys.argv) < 8:
        print("usage: homework_runner.py <job_id> <db> <root> <work_dir> <log> <action> <result> [args...]",
              file=sys.stderr)
        return 2

    job_id = int(sys.argv[1])
    db_path = Path(sys.argv[2]).resolve()
    project_root = Path(sys.argv[3]).resolve()
    work_dir = Path(sys.argv[4]).resolve()
    log_path = Path(sys.argv[5]).resolve()
    action = sys.argv[6]
    result_path = Path(sys.argv[7]).resolve()
    extra_args = sys.argv[8:]

    config_path = work_dir / "config.ini"
    exit_code = 1
    error_text = ""

    try:
        with log_path.open("a", encoding="utf-8", buffering=1) as log:
            log.write(f"[{log_stamp()}] 作业任务 #{job_id} 开始（{action}）\n")
            command = [
                sys.executable, "-u", str(project_root / "homework_cli.py"),
                "-c", str(config_path), "--output", str(result_path), action,
            ] + list(extra_args)
            process = subprocess.run(
                command,
                cwd=work_dir,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={
                    **os.environ,
                    "PYTHONPATH": str(project_root),
                    "PYTHONUNBUFFERED": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "CHAOXING_NONINTERACTIVE": "1",
                    "TMPDIR": str(work_dir),
                    "XDG_CACHE_HOME": str(work_dir / ".cache"),
                },
            )
            exit_code = process.returncode
            log.write(f"[{log_stamp()}] 作业任务 #{job_id} 结束（exit={exit_code}）\n")

        payload_text = _read_result(result_path)
        summary = _summarize(payload_text)
        if summary:
            parsed = json.loads(summary)
            ok = bool(parsed.get("ok"))
            error_text = parsed.get("error", "") or ""
        else:
            ok = False
            error_text = "任务没有产出结果 JSON，请查看日志"
            summary = json.dumps({"ok": False, "action": action, "error": error_text},
                                 ensure_ascii=False)

        status = "success" if (exit_code == 0 and ok) else "failed"
        update_job(db_path, job_id, status, exit_code, summary, error_text)
    except BaseException as exc:  # noqa: BLE001 - 后台任务要把失败也记下来
        try:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"[{log_stamp()}] runner error: {type(exc).__name__}: {exc}\n")
        except OSError:
            pass
        message = f"{type(exc).__name__}: {exc}"
        update_job(db_path, job_id, "failed", exit_code,
                   json.dumps({"ok": False, "action": action, "error": message},
                              ensure_ascii=False),
                   message)
    finally:
        for sensitive_path in (config_path, work_dir / "cookies.txt", work_dir / "cache.json",
                               result_path):
            try:
                sensitive_path.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
