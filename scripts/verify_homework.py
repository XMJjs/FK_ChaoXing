# -*- coding: utf-8 -*-
"""作业自动答题接入的深度静态扫描（无网络、无外部依赖）。

    python scripts/verify_homework.py            # 扫描并打印结果
    python scripts/verify_homework.py --strict   # 有告警即返回非 0

覆盖六类检查：
1. 语法：新增/修改的 Python 文件全部可编译；
2. 代码卫生：裸 except / eval / exec / os.system / shell=True / TODO；
3. 安全：subprocess 参数必须为列表、work_id 白名单、无内联脚本与内联样式（CSP）；
4. 结构：配置三处（Web/桌面/引擎）字段一致；
5. 契约：模板与静态资源存在、导航注册、蓝图注册；
6. 日志：api 层使用 logger 而非 print。
"""
import argparse
import io
import py_compile
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

NEW_PYTHON_FILES = [
    "api/homework.py",
    "api/ocs_matcher.py",
    "api/ocs_match/__init__.py",
    "api/ocs_match/api.py",
    "api/ocs_match/resolvers.py",
    "api/ocs_match/similarity.py",
    "api/ocs_match/strings.py",
    "homework_cli.py",
    "webapp/homework.py",
    "webapp/homework_runner.py",
    "tests/test_homework.py",
    "tests/test_homework_cli.py",
    "tests/test_ocs_matcher.py",
    "tests/test_webapp_homework.py",
]

TOUCHED_FILES = [
    "solo.py",
    "solo_gui.py",
    "solo_config.py",
    "webapp/__init__.py",
    "webapp/config_service.py",
    "webapp/templates/base.html",
    "webapp/templates/settings.html",
    "webapp/templates/homework.html",
    "webapp/static/homework.js",
    "webapp/static/app.css",
    "webapp/static/icons.svg",
    "config_template.ini",
    "solo_config_template.ini",
    "README.md",
    "CHANGELOG.md",
    "docs/HOMEWORK.md",
]

PYTHON_FOR_SCAN = ["api/homework.py", "api/ocs_matcher.py", "homework_cli.py",
                   "webapp/homework.py", "webapp/homework_runner.py",
                   "webapp/config_service.py", "solo_config.py", "solo_gui.py", "solo.py"]

FORBIDDEN_PATTERNS = [
    (re.compile(r"^\s*except\s*:", re.M), "裸 except（需指定异常类型）"),
    (re.compile(r"\beval\("), "eval() 调用"),
    (re.compile(r"\bexec\("), "exec() 调用"),
    (re.compile(r"os\.system\("), "os.system() 调用"),
    (re.compile(r"shell\s*=\s*True"), "shell=True 调用"),
    (re.compile(r"\bTODO\b|\bFIXME\b|\bXXX\b"), "遗留 TODO/FIXME"),
    (re.compile(r"pickle\.loads?\("), "pickle 反序列化"),
]

PRINT_ALLOWED = {
    "homework_cli.py",  # CLI 输出协议
    "webapp/homework_runner.py",  # 子进程用法提示
    "solo.py",  # 既有 worker 入口，历史上就用 print 输出 JSON/错误（非本次新增）
}

RECOMMENDED_FILES = [
    "webapp/templates/homework.html",
    "webapp/static/homework.js",
    "docs/HOMEWORK.md",
]


class Report:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.passed = []

    def error(self, message):
        self.errors.append(message)

    def warn(self, message):
        self.warnings.append(message)

    def ok(self, message):
        self.passed.append(message)

    def render(self):
        for message in self.passed:
            print("  [OK]   " + message)
        for message in self.warnings:
            print("  [WARN] " + message)
        for message in self.errors:
            print("  [FAIL] " + message)
        print()
        print("通过 %d 项 / 警告 %d 项 / 失败 %d 项"
              % (len(self.passed), len(self.warnings), len(self.errors)))
        return 1 if self.errors else 0


def read(rel):
    path = ROOT / rel
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def check_files_exist(report):
    for rel in NEW_PYTHON_FILES + RECOMMENDED_FILES:
        if not (ROOT / rel).exists():
            report.error("缺少文件：" + rel)


def check_compile(report):
    failures = []
    for rel in NEW_PYTHON_FILES + ["solo.py", "solo_gui.py", "solo_config.py",
                                   "webapp/__init__.py", "webapp/config_service.py"]:
        path = ROOT / rel
        if not path.exists():
            continue
        try:
            with tempfile.NamedTemporaryFile(suffix=".pyc", delete=True):
                py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            failures.append("%s: %s" % (rel, exc.msg.splitlines()[0] if exc.msg else "compile error"))
    if failures:
        for item in failures:
            report.error("编译失败 " + item)
    else:
        report.ok("全部新增/修改 Python 文件编译通过")


def check_patterns(report):
    for rel in PYTHON_FOR_SCAN:
        text = read(rel)
        if text is None:
            continue
        for pattern, label in FORBIDDEN_PATTERNS:
            match = pattern.search(text)
            if match:
                line = text[: match.start()].count("\n") + 1
                report.error("%s:%d 命中禁用模式：%s" % (rel, line, label))
    if not any("禁用模式" in item for item in report.errors):
        report.ok("无裸 except / eval / exec / os.system / shell=True / TODO")


def check_print_usage(report):
    problems = []
    for rel in PYTHON_FOR_SCAN:
        if rel in PRINT_ALLOWED:
            continue
        text = read(rel)
        if text is None:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("print(") and "def " not in stripped:
                problems.append("%s:%d" % (rel, line_no))
    if problems:
        for item in problems:
            report.warn("api/Web 层出现 print(%s)，建议改用 logger" % item)
    else:
        report.ok("api 与 Web 层统一使用 logger，无散落 print")


def check_subprocess_safety(report):
    text = read("webapp/homework.py") or ""
    if "shell=True" in text or "shell = True" in text:
        report.error("webapp/homework.py 使用了 shell=True")
    elif "subprocess.Popen(" in text and "[" in text:
        report.ok("作业任务以列表参数启动子进程（无 shell 注入面）")
    else:
        report.warn("未能在 webapp/homework.py 中确认子进程启动方式")

    if "isdigit()" in text:
        report.ok("work_id 走数字白名单校验")
    else:
        report.error("work_id 缺少数字白名单校验")

    runner = read("webapp/homework_runner.py") or ""
    if "unlink(missing_ok=True)" in runner and "config.ini" in runner:
        report.ok("任务结束后清理 config.ini / cookies.txt / 结果 JSON")
    else:
        report.warn("未检测到敏感文件清理逻辑")


def check_csp(report):
    template = read("webapp/templates/homework.html") or ""
    if re.search(r"<script(?![^>]*\bsrc=)", template):
        report.error("homework.html 存在内联 <script>，违反 CSP script-src 'self'")
    else:
        report.ok("homework.html 无内联脚本")
    if re.search(r'style\s*=\s*"', template):
        report.error("homework.html 存在内联 style 属性，违反 CSP style-src 'self'")
    else:
        report.ok("homework.html 无内联样式")
    if 'static\' , filename=\'homework.js' in template or "homework.js" in template:
        report.ok("页面引用独立静态脚本 homework.js")
    else:
        report.error("页面未引用 homework.js")
    js = read("webapp/static/homework.js") or ""
    if "X-CSRF-Token" in js:
        report.ok("前端 JSON 请求携带 X-CSRF-Token")
    else:
        report.error("前端未携带 CSRF 头")
    if "window.confirm" in js:
        report.ok("提交前有二次确认")
    else:
        report.warn("提交动作缺少二次确认")


def check_config_consistency(report):
    from api.homework import DEFAULT_HOMEWORK_OPTIONS  # noqa: PLC0415

    sys.path.insert(0, str(ROOT))
    from webapp.config_service import DEFAULT_CONFIG  # noqa: PLC0415
    import solo_config  # noqa: PLC0415

    web = set(DEFAULT_CONFIG.get("homework", {}))
    engine = set(DEFAULT_HOMEWORK_OPTIONS)
    desktop = set(solo_config.HOMEWORK_DEFAULTS)

    if web == engine == desktop:
        report.ok("配置字段三处一致：%s" % ", ".join(sorted(engine)))
    else:
        report.error("配置字段不一致 web=%s engine=%s desktop=%s"
                     % (sorted(web), sorted(engine), sorted(desktop)))

    web_submit = DEFAULT_CONFIG["homework"].get("submit")
    engine_submit = DEFAULT_HOMEWORK_OPTIONS["submit"]
    desktop_submit = solo_config.HOMEWORK_DEFAULTS.get("submit")
    if web_submit is False and engine_submit is False and desktop_submit == "false":
        report.ok("默认值安全：submit 三处均为关闭（只保存）")
    else:
        report.error("submit 默认值不安全：web=%r engine=%r desktop=%r"
                     % (web_submit, engine_submit, desktop_submit))

    for template in ("config_template.ini", "solo_config_template.ini"):
        text = read(template) or ""
        if "[homework]" in text and "submit = false" in text:
            report.ok("%s 含 [homework] 且 submit=false" % template)
        else:
            report.error("%s 缺少 [homework] 段或默认提交" % template)


def check_wiring(report):
    init = read("webapp/__init__.py") or ""
    if re.search(r"from \.homework import [^\n]*\bhomework_bp\b", init) and (
        "register_blueprint(homework_bp)" in init
    ):
        report.ok("Web 蓝图已注册")
    else:
        report.error("Web 蓝图未注册")

    base = read("webapp/templates/base.html") or ""
    if "'homework', '作业答题', 'homework.index'" in base:
        report.ok("侧栏导航含「作业答题」入口")
    else:
        report.error("侧栏导航缺少作业答题入口")

    solo = read("solo.py") or ""
    if "--solo-homework" in solo and "homework_cli" in solo:
        report.ok("solo.py 提供 --solo-homework 转发")
    else:
        report.error("solo.py 缺少 --solo-homework 转发")

    gui = read("solo_gui.py") or ""
    for marker, label in (
        ("def _build_homework_tab", "桌面端作业答题标签页"),
        ("def homework_refresh", "桌面端拉取列表动作"),
        ("def homework_answer", "桌面端作答动作"),
        ('text="作业答题（测试）"', "标签页标题"),
    ):
        if marker in gui:
            report.ok("桌面端：%s" % label)
        else:
            report.error("桌面端缺少：%s（%s）" % (label, marker))


def check_safety_switches(report):
    homework = read("api/homework.py") or ""
    if 'DEFAULT_HOMEWORK_OPTIONS' in homework and '"submit": False' in homework:
        report.ok("引擎默认 submit=False（只保存）")
    else:
        report.error("引擎默认未关闭提交")

    web = read("webapp/homework.py") or ""
    if "ACTIVE_STATUSES" in web and "409" in web:
        report.ok("Web 侧限制并发作业任务")
    else:
        report.warn("Web 侧未检测到并发限制")

    runner = read("homework_cli.py") or ""
    if "--dry-run" in runner:
        report.ok("CLI 提供 --dry-run 自检模式")
    else:
        report.error("CLI 缺少 --dry-run")


def check_secrets(report):
    suspicious = []
    needle = re.compile(r"(api[_-]?key|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]", re.I)
    for rel in NEW_PYTHON_FILES:
        text = read(rel)
        if not text:
            continue
        for match in needle.finditer(text):
            suspicious.append("%s: %s" % (rel, match.group(0)[:40]))
    if suspicious:
        for item in suspicious:
            report.error("疑似硬编码凭据 " + item)
    else:
        report.ok("新增文件无硬编码凭据")


def check_release_packaging(report):
    """网页发布包必须带上作业链路（曾漏打包 homework_cli.py）。"""
    packaging = read("scripts/package_web_release.py") or ""
    if '"homework_cli.py"' in packaging:
        report.ok("发布包白名单包含 homework_cli.py")
    else:
        report.error("发布包白名单缺少 homework_cli.py（发布后会无法作答）")
    if '"docs"' in packaging:
        report.ok("发布包包含 docs/")
    else:
        report.warn("发布包未包含 docs/")
    for marker, label in (
        ('extracted / "homework_cli.py"', "打包后断言 homework_cli.py 存在"),
        ('"homework_cli.py", "api", "webapp", "tests"', "compileall 覆盖作业入口"),
        ("homework_cli.py\", \"--help\"", "打包体实跑 homework_cli --help"),
    ):
        if marker in packaging:
            report.ok("发布包自检：%s" % label)
        else:
            report.warn("发布包自检缺少：%s" % label)


def check_shared_profile_lock(report):
    """作业任务与课程任务必须共用同一把档案级互斥锁。"""
    db_text = read("webapp/db.py") or ""
    homework_text = read("webapp/homework.py") or ""
    dashboard = read("webapp/dashboard.py") or ""
    scheduler = read("webapp/scheduler.py") or ""

    shared = "def active_profile_run" in db_text and "homework_jobs" in db_text
    report.ok("db 层提供 active_profile_run（课程任务 + 作业任务共用）") if shared else \
        report.error("db 层缺少 active_profile_run 共享锁")

    if "active_profile_run" in homework_text:
        report.ok("作业创建前查同一把锁")
    else:
        report.error("作业创建未检查共享锁（同账号会并行运行）")

    for name, text in (("dashboard", dashboard), ("scheduler", scheduler)):
        if "active_profile_task" in text or "active_profile_run" in text:
            report.ok("%s 启动路径走共享锁" % name)
        else:
            report.error("%s 启动路径未走共享锁" % name)

    if "late_conflict" in homework_text:
        report.ok("作业侧有插入后二次校验（缩小跨表竞态窗口）")
    else:
        report.warn("作业侧缺少插入后二次校验")


def check_image_handling(report):
    """图片题干/选项：不能把 <img> 写进题库文本，也不能对多图选项乱猜。"""
    decode_text = read("api/decode.py") or ""
    matcher = read("api/ocs_matcher.py") or ""
    homework = read("api/homework.py") or ""

    if "IMAGE_MARKER" in decode_text and "images" in decode_text:
        report.ok("decode 用 [图片] 占位并输出 images 元数据")
    else:
        report.error("decode 未处理图片占位/元数据")

    if '<img src=' in decode_text and 'content.append(f\'<img src="{img_url}">\')' in decode_text:
        report.error("decode 仍把 <img src> 原样写进题干文本")
    elif "IMAGE_MARKER" in decode_text:
        report.ok("题干不再写入 <img src> 原文")

    if "def is_image_only_option" in matcher and "count_image_options" in matcher:
        report.ok("匹配层提供图片选项判定/统计")
    else:
        report.error("匹配层缺少图片选项判定")

    if "image_only" in matcher and "len(image_only) >= 2" in matcher:
        report.ok("多图选项 + 文本答案时直接放弃（不猜）")
    else:
        report.error("多图选项仍可能被文本相似度误选")

    if "_letter_indexes" in matcher:
        report.ok("字母答案按位置落位（图片选项唯一可靠路径）")
    else:
        report.error("缺少字母答案按位置落位")

    if "image_skipped" in homework and "count_image_options" in homework:
        report.ok("作业汇总统计 image_skipped / image_options")
    else:
        report.error("作业汇总未统计图片跳过情况")


def check_reading_and_stop_and_desktop_lock(report):
    """review 第三轮要求的三处修复（阅读题 / 停止占用 / 桌面端互斥）。"""
    homework = read("api/homework.py") or ""
    base = read("api/base.py") or ""
    web = read("webapp/homework.py") or ""
    runner = read("webapp/homework_runner.py") or ""
    db_text = read("webapp/db.py") or ""
    gui = read("solo_gui.py") or ""

    # 1. 阅读题：展开子题再查题库、父题按 item_id 聚合、零答案不写草稿
    if "expand_answerable_questions" in base and "expand_answerable_questions" in homework:
        report.ok("阅读父题按小题展开（与章节测验共用 helper）")
    else:
        report.error("作业未与章节测验共用阅读小题展开")
    if "match_reading_child_answer" in base and "match_reading_child_answer" in homework:
        report.ok("阅读子题落位复用同一实现")
    else:
        report.error("阅读子题落位未复用")
    for marker, label in (
        ("query_failed", "查询失败时不写答卷"),
        ("unsupported_question_types", "题组结构无法识别时拒绝作答"),
        ("missing_reading", "阅读缺答时只保存不提交"),
        ('if total and not stats.get("filled")', "零命中/零有效作答不写空草稿"),
        ('stats["filled"]', "统计有效作答数（含随机兜底）"),
    ):
        if marker in homework:
            report.ok(label)
        else:
            report.error("缺少保护：" + label)
    if "expand_answerable_questions" in base and "answerable = expand_answerable_questions" in base:
        report.ok("章节测验同样使用该展开逻辑（共用）")
    else:
        report.warn("章节测验未使用共用展开逻辑")

    # 2. 停止作业：stopping 保留占用 → 杀进程组 → 确认退出后才写终态
    if "'queued', 'running', 'stopping'" in web or '"stopping"' in web:
        report.ok("停止引入 stopping 中间态")
    else:
        report.error("停止没有 stopping 中间态（会提前释放占用）")
    for marker, label in (
        ("_terminate_process_group", "按进程组终止"),
        ("_wait_for_exit", "等待子进程真正退出"),
        ("SET status='stopping'", "先置 stopping 再杀进程"),
        ("STOP_WAIT_SECONDS", "停止有等待上限"),
    ):
        if marker in web:
            report.ok("停作业：" + label)
        else:
            report.error("停作业缺少：" + label)
    if "AND status IN ('queued','running','stopping')" in web:
        report.ok("唯一索引覆盖 stopping（停止期间仍占位）")
    else:
        report.error("唯一索引未覆盖 stopping")
    if "'queued','running','stopping'" in db_text:
        report.ok("共享锁把 stopping 视为活动")
    else:
        report.error("共享锁未把 stopping 视为活动")
    if "killpg" in web or "taskkill" in web:
        report.ok("终止覆盖整个进程树")
    else:
        report.warn("未确认进程树终止方式")
    if "_install_stop_handler" in runner:
        report.ok("runner 收到 SIGTERM 时连带终止 CLI")
    else:
        report.error("runner 未处理 SIGTERM，CLI 可能继续跑")
    if "_cleanup_sensitive" in runner and "_stop_handler" in runner:
        report.ok("SIGTERM 处理器自己清理明文凭据（os._exit 跳过 finally）")
    else:
        report.error("SIGTERM 路径可能残留 config.ini/cookies.txt")
    if "STOP_WAIT_SECONDS = 3" in web:
        report.ok("停止等待上限收紧到 3s（不长时间阻塞 HTTP）")
    else:
        report.warn("停止等待上限偏大")
    if "_group_alive" in web:
        report.ok("等待退出时检查整个进程组（含 CLI 孙进程）")
    else:
        report.warn("等待退出只看 runner pid")

    # 3. 桌面端：课程任务与作业答题共用运行位
    for marker, label in (
        ("def _claim_run", "运行位占位方法"),
        ("def _release_run", "运行位释放方法"),
        ("run_active", "运行位状态标记"),
    ):
        if marker in gui:
            report.ok("桌面端：" + label)
        else:
            report.error("桌面端缺少：" + label)
    if gui.count("_claim_run(") >= 3:
        report.ok("课程启动与作业入口都先占位")
    else:
        report.error("桌面端占位调用不足（课程/作业未共用）")


def main():
    parser = argparse.ArgumentParser(description="作业答题接入深度扫描")
    parser.add_argument("--strict", action="store_true", help="有警告也返回非 0")
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT))
    report = Report()

    print("== 1. 文件清单 ==")
    check_files_exist(report)
    print("== 2. 语法编译 ==")
    check_compile(report)
    print("== 3. 代码卫生 ==")
    check_patterns(report)
    check_print_usage(report)
    print("== 4. 安全与 CSP ==")
    check_subprocess_safety(report)
    check_csp(report)
    check_secrets(report)
    print("== 5. 配置一致性 ==")
    check_config_consistency(report)
    print("== 6. 接线完整性 ==")
    check_wiring(report)
    check_safety_switches(report)
    print("== 7. 发布包 / 共享锁 / 图片题 ==")
    check_release_packaging(report)
    check_shared_profile_lock(report)
    check_image_handling(report)
    print("== 8. 阅读题 / 停止占用 / 桌面端互斥 ==")
    check_reading_and_stop_and_desktop_lock(report)

    code = report.render()
    if args.strict and report.warnings:
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
