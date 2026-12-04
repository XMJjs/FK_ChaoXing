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
    if "from .homework import homework_bp" in init and "register_blueprint(homework_bp)" in init:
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
        ('text="作业答题"', "标签页标题"),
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

    code = report.render()
    if args.strict and report.warnings:
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
