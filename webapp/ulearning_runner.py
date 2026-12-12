"""优学院任务后台执行器。

由 ``webapp/ulearning.py`` 以子进程方式拉起：

    python webapp/ulearning_runner.py <job_id> <db_path> <project_root> <work_dir> <log_path> <action> <result_path> <store_path>

做的事：
1. 调 ``python -m ulearning <action> --payload-file ...``（与 Windows 版同一入口）；
2. 子进程的 stdout/stderr 逐行清洗后写进任务日志；
3. 把结果 JSON 写进 store 文件（课件树可能很大，不塞数据库），终态写回 ``ulearning_jobs``；
4. 结束时删除工作目录里的优学院配置（含明文账号）与 Cookie。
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

from api.log_redaction import normalize_log  # noqa: E402
from api.timeutil import beijing_now  # noqa: E402

os.environ["TZ"] = "Asia/Shanghai"
if hasattr(time, "tzset"):  # pragma: no cover - 仅 Linux 生效
    time.tzset()

MAX_STORE_BYTES = 8_000_000
"""课件树可能上千个页面；超过该体积只保留摘要，页面按需缩小课程范围重读。"""


def stamp():
    return beijing_now().isoformat(timespec="seconds")


def utc_stamp():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def update_job(db_path, job_id, status, exit_code=None, error=""):
    with sqlite3.connect(db_path, timeout=10) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            "UPDATE ulearning_jobs SET status=?, exit_code=?, finished_at=?, error=?"
            " WHERE id=? AND status IN ('queued','running')",
            (status, exit_code, utc_stamp(), error[:2000], job_id),
        )
        db.commit()


def _package_result(payload, store_path):
    """把子进程返回的 body 收成 (status, error)，结果体落 store 文件。"""
    if not isinstance(payload, dict):
        return "failed", "优学院子进程没有返回可解析的结果"
    if not payload.get("ok"):
        return "failed", str(payload.get("error") or "优学院任务失败")
    body = payload.get("result") or {}
    text = json.dumps(body, ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_STORE_BYTES:
        text = json.dumps(
            {"truncated": True, "error": "结果过大，仅保留摘要；请缩小课程范围后重试"},
            ensure_ascii=False,
        )
    try:
        store_path.write_text(text, encoding="utf-8")
    except OSError as exc:
        return "failed", f"结果写入失败：{type(exc).__name__}"
    return "success", ""


def main():
    job_id = int(sys.argv[1])
    db_path = Path(sys.argv[2]).resolve()
    project_root = Path(sys.argv[3]).resolve()
    work_dir = Path(sys.argv[4]).resolve()
    log_path = Path(sys.argv[5]).resolve()
    action = sys.argv[6]
    store_path = Path(sys.argv[7]).resolve()
    result_path = work_dir / "result.json"
    payload_path = work_dir / "payload.json"
    output_path = result_path
    exit_code = 1
    try:
        with log_path.open("a", encoding="utf-8", buffering=1) as log:
            log.write(f"[{stamp()}] 优学院任务启动（{action}）\n")
            with subprocess.Popen(
                [sys.executable, "-u", "-m", "ulearning", action,
                 "--payload-file", str(payload_path), "--output", str(output_path),
                 "--app-dir", str(work_dir), "-c", str(work_dir / "config.ini")],
                cwd=work_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8", errors="replace",
                env={
                    **os.environ,
                    "PYTHONPATH": str(project_root),
                    "PYTHONUNBUFFERED": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "CHAOXING_NONINTERACTIVE": "1",
                    "TMPDIR": str(work_dir),
                },
            ) as process:
                for line in process.stdout:
                    clean = normalize_log(line)
                    if clean.strip():
                        log.write(clean.rstrip() + "\n")
                exit_code = process.wait()
            body = {}
            if output_path.exists():
                try:
                    body = json.loads(output_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    body = {"ok": False, "error": "优学院返回结果不是合法 JSON"}
            elif exit_code != 0:
                body = {"ok": False, "error": f"优学院子进程异常退出（退出码 {exit_code}）"}
            status, error = _package_result(body, store_path)
            log.write(f"[{stamp()}] 任务结束：{'成功' if status == 'success' else '失败'}"
                      f"（退出码 {exit_code}）\n")
        update_job(db_path, job_id, status, exit_code, error)
    except BaseException as exc:  # noqa: BLE001 - 任何异常都要落终态
        try:
            with log_path.open("a", encoding="utf-8") as log:
                log.write(normalize_log(f"[{stamp()}] ERROR runner: {type(exc).__name__}: {exc}\n"))
        except OSError:
            pass
        update_job(db_path, job_id, "failed", exit_code, f"{type(exc).__name__}: {exc}")
    finally:
        for name in ("payload.json", "result.json", "config.ini", "cookies.txt", "cache.json"):
            try:
                (work_dir / name).unlink(missing_ok=True)
            except OSError:
                pass
        # ucourse_data 里有明文账号密码与登录 Cookie，必须一并清掉
        for path in (work_dir / "ucourse_data",):
            try:
                if path.is_dir():
                    for child in sorted(path.rglob("*"), reverse=True):
                        child.unlink() if child.is_file() else child.rmdir()
                    path.rmdir()
            except OSError:
                pass


if __name__ == "__main__":
    main()
