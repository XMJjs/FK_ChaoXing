# -*- coding: utf-8 -*-
"""作业自动答题命令行入口（Web 工作台与 Windows 助手共用）。

用法：

    # 1) 列出所有课程的作业（只读，不答题）
    python homework_cli.py -c config.ini list --output works.json

    # 2) 解析题目并看覆盖率（不提交、不保存，安全自检）
    python homework_cli.py -c config.ini answer --dry-run --output report.json

    # 3) 正式作答（是否真提交由 [homework] submit 决定）
    python homework_cli.py -c config.ini answer --output report.json

    # 4) 只处理指定作业
    python homework_cli.py -c config.ini answer --work-id 123456 --work-id 654321

    # 5) 导出某份作业的原始 HTML（页面结构变动时排查解析用）
    python homework_cli.py -c config.ini dump --work-id 123456 --dump-dir ./dump

`solo.py --solo-homework <action>` 只是本入口的转发，二者行为完全一致。
"""

import argparse
import configparser
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from api.config import GlobalConst  # noqa: E402

EXIT_OK = 0
EXIT_LOGIN = 1
EXIT_CONFIG = 2
EXIT_RUNTIME = 3


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_config(config_path: Path) -> Dict[str, Dict[str, Any]]:
    """读取 config.ini 的 common / tiku / homework 三段。"""
    parser = configparser.ConfigParser(interpolation=None)
    if not parser.read(str(config_path), encoding="utf-8"):
        raise FileNotFoundError(f"找不到配置文件：{config_path}")

    sections: Dict[str, Dict[str, Any]] = {"common": {}, "tiku": {}, "homework": {}}
    for name in sections:
        if parser.has_section(name):
            sections[name] = dict(parser.items(name))
    return sections


def _make_chaoxing(common: Dict[str, Any], config_path: Path):
    """登录超星，返回 Chaoxing 实例（作业与课程共用同一会话）。"""
    from api.base import Account, Chaoxing, SessionManager
    from api.cookies import save_cookies

    username = str(common.get("username", "")).strip()
    password = str(common.get("password", "")).strip()
    use_cookies = _bool(common.get("use_cookies"), False)
    cookies_text = str(common.get("cookies", "")).strip()
    if not use_cookies and (not username or not password):
        raise ValueError("请在配置中填写账号密码，或启用 Cookie 登录")

    GlobalConst.COOKIES_PATH = str(config_path.resolve().parent / "cookies.txt")
    SessionManager._instance = None
    session = SessionManager.get_session()
    if use_cookies and cookies_text:
        session.cookies.clear()
        session.cookies.update(_parse_cookies(cookies_text))
        save_cookies(session)

    user_agent = str(common.get("user_agent", "") or "").strip()
    if user_agent:
        os.environ["CHAOXING_USER_AGENT"] = user_agent

    client = Chaoxing(account=Account(username, password))
    result = client.login(login_with_cookies=use_cookies)
    if not result.get("status"):
        raise PermissionError(f"登录失败：{result.get('msg', '未知错误')}")
    return client


def _parse_cookies(value: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for item in value.split(";"):
        item = item.strip()
        if "=" in item:
            key, cookie_value = item.split("=", 1)
            if key.strip():
                cookies[key.strip()] = cookie_value.strip()
    return cookies


def _make_tiku(tiku_config: Dict[str, Any], config_path: Path):
    """按配置构建题库；未配置时返回 None（作业仍可列出，但无法作答）。"""
    if not tiku_config:
        return None
    from api.ai_setup import effective_answer_config
    from api.answer import Tiku

    if not effective_answer_config(tiku_config).get("provider"):
        return None
    tiku = Tiku.get_tiku_from_config(tiku_config, config_path=str(config_path))
    tiku.init_tiku()
    return tiku


def _apply_course_filter(courses: List[Dict[str, Any]], course_list: Any) -> List[Dict[str, Any]]:
    if not course_list:
        return courses
    if isinstance(course_list, str):
        wanted = [item.strip() for item in course_list.split(",") if item.strip()]
    else:
        wanted = [str(item).strip() for item in course_list if str(item).strip()]
    if not wanted:
        return courses
    return [course for course in courses
            if str(course.get("title", "")) in wanted or str(course.get("courseId", "")) in wanted]


def _emit(payload: Dict[str, Any], output: Optional[Path]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    else:
        print("HOMEWORK_JSON:" + json.dumps(payload, ensure_ascii=False))


def _homework_options(sections: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    from api.homework import HomeworkPlanner

    return HomeworkPlanner.normalize_options(sections.get("homework") or {})


def action_list(args) -> int:
    from api.homework import HomeworkClient

    sections = load_config(Path(args.config))
    client = _make_chaoxing(sections["common"], Path(args.config))
    courses = _apply_course_filter(client.get_course_list(), sections["common"].get("course_list"))

    homework_client = HomeworkClient()
    pairs = homework_client.list_all(courses)
    items = []
    for course, item in pairs:
        data = item.to_dict()
        data["course_name"] = str(course.get("title", "") or "")
        items.append(data)

    payload = {
        "ok": True,
        "action": "list",
        "courses": [{"courseId": c.get("courseId"), "title": c.get("title")} for c in courses],
        "items": items,
        "total": len(items),
        "error": "",
    }
    # 空列表时区分「确实没有作业」与「查询失败（登录失效/端点不可用）」
    if not items and homework_client.last_error:
        payload["ok"] = False
        payload["error"] = homework_client.last_error
    _emit(payload, Path(args.output) if args.output else None)
    return EXIT_OK


def action_answer(args) -> int:
    from api.homework import HomeworkClient, HomeworkRunner

    config_path = Path(args.config)
    sections = load_config(config_path)
    options = _homework_options(sections)
    if not options.get("enabled", True):
        _emit({"ok": False, "action": "answer",
               "error": "[homework] enabled=false：作业答题已暂停，请先在配置中启用"},
              Path(args.output) if args.output else None)
        return EXIT_CONFIG
    if args.submit:
        options["submit"] = True
    if args.save_only:
        options["submit"] = False

    client = _make_chaoxing(sections["common"], config_path)
    courses = _apply_course_filter(client.get_course_list(), sections["common"].get("course_list"))
    tiku = _make_tiku(sections.get("tiku") or {}, config_path)

    runner = HomeworkRunner(chaoxing=client, tiku=tiku,
                            client=HomeworkClient(), options=options)

    if args.dry_run:
        # 只解析 + 覆盖率，不调用提交接口；筛选规则与正式作答完全一致
        selected = runner.select_targets(courses, args.work_id or None)
        report = {"ok": True, "action": "dry-run", "results": [], "error": ""}
        for _course, item in selected:
            entry = {"work_id": item.work_id, "title": item.title, "ok": False,
                     "total": 0, "hit": 0, "cover_rate": 0.0, "error": ""}
            try:
                questions = runner.client.fetch_detail(item)
                hit, total = runner._fill_questions(questions)
                stats = getattr(runner, "last_stats", {}) or {}
                entry.update(
                    ok=not stats.get("unsupported") and not stats.get("query_failed"),
                    total=total, hit=hit,
                    cover_rate=(hit / total) if total else 0.0,
                    reading_questions=stats.get("reading_questions", 0),
                    missing_reading=stats.get("missing_reading", 0),
                    image_questions=stats.get("image_questions", 0),
                    image_skipped=stats.get("image_skipped", 0),
                )
                if stats.get("unsupported"):
                    entry["error"] = "题目结构无法安全作答：" + ", ".join(stats["unsupported"])
                elif stats.get("query_failed"):
                    entry["error"] = "题库查询失败（未写入）"
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {exc}"
            report["results"].append(entry)
        report["total_works"] = len(report["results"])
        if not report["results"] and getattr(runner.client, "last_error", ""):
            report["ok"] = False
            report["error"] = runner.client.last_error
        _emit(report, Path(args.output) if args.output else None)
        return EXIT_OK

    summary = runner.run(courses, submit=options["submit"],
                         work_ids=args.work_id or None)
    summary["action"] = "answer"
    _emit(summary, Path(args.output) if args.output else None)
    return EXIT_OK if summary.get("failed", 0) == 0 else EXIT_RUNTIME


def action_dump(args) -> int:
    from api.homework import HomeworkClient

    config_path = Path(args.config)
    sections = load_config(config_path)
    client = _make_chaoxing(sections["common"], config_path)
    courses = _apply_course_filter(client.get_course_list(), sections["common"].get("course_list"))

    homework_client = HomeworkClient()
    pairs = homework_client.list_all(courses)
    wanted = set(args.work_id or [])
    dump_dir = Path(args.dump_dir or "homework-dump")
    dump_dir.mkdir(parents=True, exist_ok=True)

    saved = []
    for _course, item in pairs:
        if wanted and item.work_id not in wanted:
            continue
        try:
            response = homework_client.session.get(
                "https://mooc1.chaoxing.com/mooc-ans/api/work",
                params={"api": "1", "workId": item.work_id,
                        "jobid": item.job_id or f"work-{item.work_id}",
                        "classId": item.class_id, "courseId": item.course_id,
                        "mooc2": "1", "ut": "s"},
                timeout=20,
            )
            target = dump_dir / f"{item.work_id}.html"
            target.write_text(response.text, encoding="utf-8")
            saved.append(str(target))
        except Exception as exc:
            saved.append(f"{item.work_id}: {type(exc).__name__}: {exc}")

    _emit({"ok": True, "action": "dump", "files": saved, "error": ""},
          Path(args.output) if args.output else None)
    return EXIT_OK


def _common_options(suppress: bool = False) -> argparse.ArgumentParser:
    """``-c/--output`` 同时挂在主命令与子命令上，允许两种书写顺序。

    子命令用 ``SUPPRESS`` 默认值，避免把主命令已解析的值覆盖成 None。
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "-c", "--config",
        default=argparse.SUPPRESS if suppress else str(APP_DIR / "config.ini"),
        help="配置文件路径",
    )
    parser.add_argument(
        "--output",
        default=argparse.SUPPRESS if suppress else None,
        help="结果 JSON 输出路径",
    )
    return parser


def build_parser() -> argparse.ArgumentParser:
    common = _common_options()
    common_sub = _common_options(suppress=True)

    parser = argparse.ArgumentParser(description="超星作业自动答题", parents=[common])
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list", parents=[common_sub], help="列出作业")

    answer = sub.add_parser("answer", parents=[common_sub], help="作答作业")
    answer.add_argument("--work-id", action="append", default=[], help="只处理指定作业，可重复")
    answer.add_argument("--dry-run", action="store_true", help="只解析题目与覆盖率，不提交")
    answer.add_argument("--submit", action="store_true", help="强制提交（覆盖配置）")
    answer.add_argument("--save-only", action="store_true", help="只保存不提交（覆盖配置）")

    dump = sub.add_parser("dump", parents=[common_sub], help="导出作业原始 HTML")
    dump.add_argument("--work-id", action="append", default=[], help="只导出指定作业，可重复")
    dump.add_argument("--dump-dir", default="homework-dump", help="导出目录")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    os.environ.setdefault("CHAOXING_NONINTERACTIVE", "1")
    try:
        if args.action == "list":
            return action_list(args)
        if args.action == "answer":
            return action_answer(args)
        if args.action == "dump":
            return action_dump(args)
        _emit({"ok": False, "error": f"未知动作：{args.action}"}, None)
        return EXIT_CONFIG
    except FileNotFoundError as exc:
        _emit({"ok": False, "error": str(exc)}, Path(args.output) if args.output else None)
        return EXIT_CONFIG
    except PermissionError as exc:
        _emit({"ok": False, "error": str(exc)}, Path(args.output) if args.output else None)
        return EXIT_LOGIN
    except ValueError as exc:
        _emit({"ok": False, "error": str(exc)}, Path(args.output) if args.output else None)
        return EXIT_CONFIG
    except Exception as exc:  # 兜底：任何异常都返回结构化 JSON，前端可展示
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
              Path(args.output) if getattr(args, "output", None) else None)
        return EXIT_RUNTIME


if __name__ == "__main__":
    raise SystemExit(main())
