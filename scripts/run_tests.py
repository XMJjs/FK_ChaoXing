# -*- coding: utf-8 -*-
"""分批跑全部测试，避免单进程累积过多 Tk / Flask 实例被 Windows 资源限制杀掉。

    python scripts/run_tests.py            # 顺序跑三批并汇总
    python scripts/run_tests.py --batch B  # 只跑某一批

批次划分：
    A 单元（api 层 / 作业引擎 / CLI / 课程任务）
    B Web（Flask 应用）
    C Desktop（Tk 单人助手）

一次性 `python -m unittest discover -s tests` 在本机跑满 200+ 用例时可能中途
被系统终止（既有 test_video_completion 的双重轮次 + 大量窗口/线程），
因此提供本脚本作为可重复的验收入口；单批失败会以退出码 1 结束。
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BATCHES = {
    "A": [
        "tests.test_answer_check_dunhao",
        "tests.test_completed_chapter_verification",
        "tests.test_completion_submission",
        "tests.test_course_filter",
        "tests.test_force_video_time",
        "tests.test_grouped_questions",
        "tests.test_homework",
        "tests.test_homework_cli",
        "tests.test_homework_images",
        "tests.test_homework_reading",
        "tests.test_job_processor",
        "tests.test_log_redaction",
        "tests.test_ocs_matcher",
        "tests.test_packaging_manifest",
        "tests.test_runtime_options",
        "tests.test_scheduling",
        "tests.test_timeutil",
        "tests.test_ulearning",
        "tests.test_video_completion",
    ],
    "B": [
        "tests.test_webapp",
        "tests.test_webapp_homework",
        "tests.test_webapp_ulearning",
    ],
    "C": [
        "tests.test_solo_ai",
        "tests.test_solo_config",
        "tests.test_solo_desktop",
        "tests.test_solo_history",
        "tests.test_solo_homework",
    ],
}


def run_batch(name):
    modules = BATCHES[name]
    print("== 批次 %s（%d 个模块）==" % (name, len(modules)), flush=True)
    process = subprocess.run(
        [sys.executable, "-m", "unittest", *modules],
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    tail = [line for line in (process.stdout or "").splitlines() if line.strip()]
    summary = [line for line in tail if line.startswith("Ran ") or line in ("OK",) or line.startswith("FAILED")]
    for line in summary:
        print("   " + line)
    if process.returncode != 0:
        print("   失败输出（末尾 40 行）：")
        for line in tail[-40:]:
            print("   " + line)
    return process.returncode


def main():
    parser = argparse.ArgumentParser(description="分批运行测试")
    parser.add_argument("--batch", choices=sorted(BATCHES), default=None)
    args = parser.parse_args()

    names = [args.batch] if args.batch else sorted(BATCHES)
    failures = [name for name in names if run_batch(name) != 0]

    print()
    if failures:
        print("失败批次：" + ", ".join(failures))
        return 1
    print("全部批次通过：%s" % ", ".join(names))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
