"""Machine-readable results for supervised course runs."""
import json
import os
from pathlib import Path


RESULT_ENV = "CHAOXING_COURSE_RESULT"
RESULT_LABELS = {
    "completed": "平台已确认所选课程全部完成",
    "incomplete": "仍有章节未获平台完成确认",
    "no_courses": "没有读取到可验证的课程或章节",
    "login_failed": "登录失败，请检查账号或 Cookie",
    "failed": "运行出错，请查看日志",
    "missing_result": "进程未返回有效的完成结果",
    "launch_failed": "任务未能启动",
    "process_lost": "任务进程意外退出",
    "interrupted": "本次任务已停止",
}


def write_result(path, outcome, pending=0):
    Path(path).write_text(json.dumps({"outcome": outcome, "pending": pending}), encoding="utf-8")


def read_result(path, exit_code):
    try:
        with Path(path).open(encoding="utf-8") as source:
            data = json.loads(source.read(4096))
        outcome, pending = data["outcome"], data["pending"]
        if outcome not in {"completed", "incomplete", "no_courses", "login_failed", "failed", "interrupted"}:
            raise ValueError
        if type(pending) is not int or pending < 0 or (outcome == "completed" and (exit_code != 0 or pending)):
            raise ValueError
        return outcome, pending
    except (OSError, ValueError, TypeError, KeyError):
        return "missing_result", 0


def clear_result(path):
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
