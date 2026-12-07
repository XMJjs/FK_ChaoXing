import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api.timeutil import beijing_now
from api.log_redaction import normalize_log
from api.task_result import RESULT_ENV, RESULT_LABELS, clear_result, read_result
from webapp.task_outcome import finish_task


os.environ["TZ"] = "Asia/Shanghai"
if hasattr(time, "tzset"):
    time.tzset()


def now():
    return beijing_now().isoformat(timespec="seconds")


def update(db_path, task_id, outcome, exit_code=None, pending=0):
    with sqlite3.connect(db_path, timeout=10) as db:
        db.execute("PRAGMA journal_mode=WAL")
        finish_task(db, task_id, outcome, exit_code, pending)


def main():
    task_id = int(sys.argv[1])
    db_path = Path(sys.argv[2]).resolve()
    project_root = Path(sys.argv[3]).resolve()
    work_dir = Path(sys.argv[4]).resolve()
    log_path = Path(sys.argv[5]).resolve()
    config_path = work_dir / "config.ini"
    result_path = work_dir / "course-result.json"
    clear_result(result_path)
    exit_code = 1
    try:
        with log_path.open("a", encoding="utf-8", buffering=1) as log:
            log.write(f"[{now()}] WebUI task runner started\n")
            with subprocess.Popen(
                [sys.executable, "-u", str(project_root / "main.py"), "-c", str(config_path)],
                cwd=work_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8", errors="replace",
                env={
                    **os.environ,
                    "PYTHONPATH": str(project_root),
                    "PYTHONUNBUFFERED": "1",
                    "CHAOXING_NONINTERACTIVE": "1",
                    "CHAOXING_TASK_DIR": str(work_dir),
                    "PYTHONIOENCODING": "utf-8",
                    RESULT_ENV: str(result_path),
                    "TMPDIR": str(work_dir),
                    "XDG_CACHE_HOME": str(work_dir / ".cache"),
                },
            ) as process:
                for line in process.stdout:
                    clean = normalize_log(line)
                    if clean.strip():
                        log.write(clean.rstrip() + "\n")
                exit_code = process.wait()
            outcome, pending = read_result(result_path, exit_code)
            log.write(f"[{now()}] {RESULT_LABELS[outcome]}（退出码 {exit_code}，未确认章节 {pending}）\n")
        update(db_path, task_id, outcome, exit_code, pending)
    except BaseException as exc:
        try:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(normalize_log(f"[{now()}] ERROR runner: {type(exc).__name__}: {exc}\n"))
        except OSError:
            pass
        update(db_path, task_id, "failed", exit_code)
    finally:
        clear_result(result_path)
        for sensitive_path in (config_path, work_dir / "cookies.txt", work_dir / "cache.json"):
            try:
                sensitive_path.unlink(missing_ok=True)
            except OSError:
                pass


if __name__ == "__main__":
    main()
