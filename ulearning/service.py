"""优学院课件的非交互入口，供单机界面调用。"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from loguru import logger

from ulearning.core.apis import CourseAPI, LoginAPI
from ulearning.core.logic.config import Config
from ulearning.core.logic.courseware_manager import CoursewareManager
from ulearning.core.logic.data_manager import DataManager
from ulearning.core.logic.http_client import HttpClient
from ulearning.core.schema import (
    ElementQuestion,
    ModelCourse,
    ModelTextbook,
    UserConfig,
)


SITE_CHOICES = {"ulearning": "优学院主站", "dgut": "东莞理工学院"}
DATA_DIR_NAME = "ucourse_data"
ACTIVE_USER = "solo"

QUESTION_TYPES = {1: "single", 2: "multiple", 3: "completion", 4: "judgement"}
"""优学院题目类型: 1单选 2多选 3填空 4判断"""

OPTION_MARK = re.compile(r"(?:^|[\n\r]|\s)([A-H])[\s.、．:：)）]", re.M)
"""题干内的选项标记, 用于从纯文本题干切出 A/B/C/D"""
HTML_TAG = re.compile(r"<[^>]+>")


def data_dir(app_dir):
    return Path(app_dir) / DATA_DIR_NAME


def load_config(app_dir):
    os.makedirs(data_dir(app_dir), exist_ok=True)
    return Config.load(config_path=str(data_dir(app_dir) / "ucourse_config.json"))


def saved_account(app_dir):
    """只读回已保存的账号，供界面预填；文件缺失或损坏时返回空字典。"""
    path = data_dir(app_dir) / "ucourse_config.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        user = (raw.get("users") or {}).get(ACTIVE_USER) or {}
        if not user.get("username"):
            return {}
        return {
            "site": user.get("site") if user.get("site") in SITE_CHOICES else "ulearning",
            "username": user["username"],
            "password": user.get("password", ""),
        }
    except (OSError, ValueError):
        return {}


def apply_account(config, site, username, password):
    username = (username or "").strip()
    if not username or not password:
        raise ValueError("请填写优学院账号和密码。")
    if site not in SITE_CHOICES:
        raise ValueError("请选择有效的优学院站点。")
    previous = config.users.get(ACTIVE_USER)
    same = bool(previous and previous.username == username and previous.site == site)
    # 同一账号同一站点复用登录态与课件树；换账号必须清空，避免串用他人进度
    reused = previous.courses if same else {}
    cookies = previous.cookies if same else {}
    token = previous.token if same else "abc"
    config.users = {
        ACTIVE_USER: UserConfig(
            site=site, username=username, password=password,
            token=token, cookies=cookies, courses=reused,
        ),
    }
    config.active_user = ACTIVE_USER
    config.save()
    return config.users[ACTIVE_USER]


def _client_from(user_config, debug):
    client = HttpClient(token=user_config.token, cookies=user_config.cookies, debug=debug)
    return client


async def login_and_list_courses(config, app_dir):
    user_config = config.users[ACTIVE_USER]
    client = _client_from(user_config, config.debug)
    login_api = LoginAPI(username=ACTIVE_USER, config=config, client=client)
    if not await login_api.check_login_status():
        await client.reset_client()
        info = await login_api.login()
        if not info:
            raise RuntimeError("优学院登录失败，请检查账号、密码和站点。")
        user_config.cookies = client.get_cookies()
        user_config.token = info.authorization
        config.save()
        client = _client_from(user_config, config.debug)
    course_api = CourseAPI(username=ACTIVE_USER, config=config, client=client)
    courses = await course_api.get_courses()
    if not courses:
        raise RuntimeError("未读取到优学院课程列表，请确认账号已加入课程。")
    payload = []
    for course in courses.courseList:
        textbooks = await course_api.get_textbooks(course_id=course.id)
        payload.append({
            "courseId": course.id,
            "name": course.name,
            "className": course.className,
            "teacherName": course.teacherName,
            "learnProgress": course.learnProgress,
            "classId": course.classId,
            "classUserId": course.classUserId,
            "textbooks": [
                {"textbookId": item.courseId, "name": item.name, "status": item.status}
                for item in (textbooks.textbooks if textbooks else [])
            ],
        })
    await client.reset_client()
    return {"user": user_config.username, "courses": payload}


async def _prepare_plan(config, course_ids, textbook_ids):
    user_config = config.users[ACTIVE_USER]
    client = _client_from(user_config, config.debug)
    login_api = LoginAPI(username=ACTIVE_USER, config=config, client=client)
    if not await login_api.check_login_status():
        # 每次运行都可能是全新的工作目录（网页版一次任务一个目录），
        # 令牌不可用时先自动登录，避免要求用户先手动「读取课程」。
        await client.reset_client()
        info = await login_api.login()
        if not info:
            raise RuntimeError("优学院登录失败，请检查账号、密码和站点。")
        user_config.cookies = client.get_cookies()
        user_config.token = info.authorization
        config.save()
        client = _client_from(user_config, config.debug)
        course_api = CourseAPI(username=ACTIVE_USER, config=config, client=client)
        login_api = LoginAPI(username=ACTIVE_USER, config=config, client=client)
        if not await login_api.check_login_status():
            raise RuntimeError("优学院登录后令牌仍无效，请稍后重试。")
    else:
        course_api = CourseAPI(username=ACTIVE_USER, config=config, client=client)
    courses = await course_api.get_courses()
    if not courses:
        raise RuntimeError("未读取到优学院课程列表。")
    plan = {}
    for course in courses.courseList:
        if course_ids and course.id not in course_ids:
            continue
        textbooks = await course_api.get_textbooks(course_id=course.id)
        picked = {}
        for item in (textbooks.textbooks if textbooks else []):
            if textbook_ids and item.courseId not in textbook_ids:
                continue
            picked[item.courseId] = ModelTextbook(
                textbook_id=item.courseId, textbook_name=item.name,
                status=item.status, limit=item.limit,
            )
        if picked:
            plan[course.id] = ModelCourse(
                course_id=course.id, course_name=course.name,
                class_id=course.classId, class_user_id=course.classUserId,
                textbooks=picked,
            )
    if not plan:
        raise RuntimeError("没有匹配到可运行的课程或教材。")
    return client, course_api, plan


def _load_tiku(config_path):
    """按 config.ini 的 [tiku] 段加载答题器；未配置时返回 None。"""
    from api.answer import Tiku
    from api.ai_setup import effective_answer_config
    import configparser

    parser = configparser.ConfigParser(interpolation=None)
    if not parser.read(config_path, encoding="utf-8") or not parser.has_section("tiku"):
        return None
    values = effective_answer_config(dict(parser.items("tiku")))
    if not values.get("provider"):
        return None
    tiku = Tiku.get_tiku_from_config(values, config_path=str(config_path))
    if tiku.__class__.__name__ == "DummyTiku":
        return None
    tiku.init_tiku()
    return tiku


def _question_kind(type_code):
    return QUESTION_TYPES.get(int(type_code or 0))


def _split_options(title):
    """从题干里切出 A/B/C/D 选项；切不出来返回空列表。"""
    title = plain_text(title)
    marks = list(OPTION_MARK.finditer(title))
    if len(marks) < 2:
        return ""
    parts = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(title)
        text = title[mark.end():end].strip().strip(";；,，")
        if not text:
            return ""
        parts.append(f"{mark.group(1)}. {text}")
    return "\n".join(parts)


def plain_text(value):
    """题干常带 HTML, 去掉标签后再切选项, 否则 <p> 会把选项标记挤在一起。"""
    text = HTML_TAG.sub("\n", str(value or ""))
    return re.sub(r"&nbsp;?", " ", text)


def _option_map(options):
    """把 'A. 甲\nB. 乙' 解析成 {'A': '甲', 'B': '乙'}。"""
    mapping = {}
    for line in options.splitlines():
        match = re.match(r"([A-H])[.、．]\s*(.+)", line.strip())
        if match:
            mapping[match.group(1)] = match.group(2).strip()
    return mapping


def _normalize(text):
    return re.sub(r"[\s，,。.；;：:、\"'“”‘’()（）]", "", str(text)).casefold()


def _letters_from_answer(answer, mapping):
    """
    把 AI 返回的答案转成选项字母。

    AI 对无图题返回的是选项正文，对图片题才返回字母，两种都要接住。
    """
    text = str(answer or "").strip()
    if not text:
        return []
    if re.fullmatch(r"[A-Ha-h](?:[\s,，、]+[A-Ha-h])*", text):
        return sorted({letter.upper() for letter in re.findall(r"[A-Ha-h]", text)})
    target = _normalize(text)
    if not target:
        return []
    # 先找完全相等的选项, 避免 "y=x" 命中 "y=x^2" 这类子串误判
    exact = sorted(letter for letter, body in mapping.items() if _normalize(body) == target)
    if exact:
        return exact
    # 多选常见 "甲；乙" 这类拼接, 按分句逐段比对
    pieces = [piece for piece in re.split(r"[;；]|(?:\s+and\s+)|、", text) if _normalize(piece)]
    if len(pieces) > 1:
        picked = []
        for piece in pieces:
            key = _normalize(piece)
            hit = sorted(letter for letter, body in mapping.items() if _normalize(body) == key)
            picked.extend(hit)
        if picked and len(set(picked)) == len(picked):
            return sorted(picked)
    return []


def _ask_tiku(tiku, question, kind):
    """向已配置的题库/AI 要一个答案, 返回 list[str] 或空列表。"""
    title = plain_text(question.question_content)
    q_info = {
        "title": title.strip(),
        "type": kind,
        "options": _split_options(title),
    }
    if kind in {"single", "multiple"} and not q_info["options"]:
        logger.warning("[优学院] 题目 {} 题干未含选项文本, AI 无法选择字母, 跳过", question.question_id)
        return []
    try:
        answer = tiku.query(q_info)
    except Exception as exc:  # 题库异常不应中断整轮刷课
        logger.warning("[优学院] 题目 {} AI 答题失败: {}", question.question_id, type(exc).__name__)
        return []
    if not answer:
        return []
    if kind in {"single", "multiple"}:
        letters = _letters_from_answer(answer, _option_map(q_info["options"]))
        if not letters:
            return []
        if kind == "single":
            return letters[:1]
        return letters
    # 判断/填空: 优学院各站点回执格式不一致, 原样上交由平台判定
    return [str(answer).strip()] if str(answer).strip() else []


async def _fill_answers(course_api, plan, tiku):
    """补全题目答案: 优先平台 correctAnswerList, 缺失时用已配置的 AI 兜底。"""
    stats = {"platform": 0, "ai": 0, "missing": 0}
    tasks = []
    for course in plan.values():
        for textbook in course.textbooks.values():
            for chapter in textbook.chapters.values():
                for section in chapter.sections.values():
                    for page in section.pages.values():
                        if page.page_content_type != 7:
                            continue
                        for element in page.elements:
                            if not isinstance(element, ElementQuestion):
                                continue
                            for question in element.questions:
                                tasks.append((question, page.page_id))
    if not tasks:
        return stats
    results = await asyncio.gather(*(
        course_api.get_question_answer_list(question_id=question.question_id, parent_id=parent_id)
        for question, parent_id in tasks
    ))
    for (question, _parent_id), result in zip(tasks, results):
        platform = (result or {}).get(question.question_id)
        if platform and platform.correctAnswerList:
            question.question_answer_list = list(platform.correctAnswerList)
            stats["platform"] += 1
            continue
        kind = _question_kind(getattr(question, "question_type", None))
        answered = _ask_tiku(tiku, question, kind) if tiku and kind else []
        if answered:
            question.question_answer_list = answered
            stats["ai"] += 1
            logger.info("[优学院] 题目 {} 平台无答案, 已用 AI 补答 {}", question.question_id, answered)
        else:
            stats["missing"] += 1
            logger.warning("[优学院] 题目 {} 无平台答案且 AI 未答, 该题将留空", question.question_id)
    logger.info(
        "[优学院] 答案补全: 平台 {} 题, AI {} 题, 未答 {} 题", stats["platform"], stats["ai"], stats["missing"],
    )
    return stats


async def _build_tree(course_api, plan):
    """补全课件树：教材 → 章 → 节 → 页面，跳过已完成的页面。"""
    parser = DataManager()
    for course in plan.values():
        for textbook in course.textbooks.values():
            info = await course_api.get_textbook_info(textbook_id=textbook.textbook_id, class_id=course.class_id)
            if not info:
                logger.warning("[优学院] 教材 {} 的目录读取失败", textbook.textbook_name)
                continue
            parser.parse_textbook_info(course_config=course, textbook_info=info[textbook.textbook_id])
            for chapter_id, chapter in textbook.chapters.items():
                detail = await course_api.get_chapter_info(chapter_id=chapter_id)
                if not detail:
                    logger.warning("[优学院] 章节 {} 读取失败", chapter.chapter_name)
                    continue
                parser.parse_chapter_info(
                    course_config=course, textbook_id=textbook.textbook_id,
                    chapter_info=detail[chapter_id],
                )
                for section_id, section in chapter.sections.items():
                    result = await course_api.get_study_record_info(section_id=section_id)
                    status, record = result[section_id]
                    if not status or not record:
                        continue
                    parser.parse_study_record_info(
                        course_config=course, textbook_id=textbook.textbook_id,
                        study_record_info=record,
                    )
    for course in list(plan.values()):
        course.prune()
        if not course.textbooks:
            plan.pop(course.course_id, None)
    return plan


def _filter_tree(plan, section_ids, page_ids):
    """按界面勾选裁剪节/页; 集合为空表示该层不过滤。"""
    if not section_ids and not page_ids:
        return plan
    for course in list(plan.values()):
        for textbook in list(course.textbooks.values()):
            for chapter in list(textbook.chapters.values()):
                for section_id, section in list(chapter.sections.items()):
                    if section_ids and section_id not in section_ids:
                        chapter.sections.pop(section_id)
                        continue
                    if page_ids:
                        for page_id in list(section.pages):
                            if page_id not in page_ids:
                                section.pages.pop(page_id)
                        if not section.pages:
                            chapter.sections.pop(section_id)
                if not chapter.sections:
                    textbook.chapters.pop(chapter.chapter_id)
            if not textbook.chapters:
                course.textbooks.pop(textbook.textbook_id)
        if not course.textbooks:
            plan.pop(course.course_id, None)
    return plan


def _prune_complete(plan):
    """按已读到的学习记录剔除完成页, 避免为已完成的题再拉答案。"""
    for course in list(plan.values()):
        course.prune(remove_complete=True)
        if not course.textbooks:
            plan.pop(course.course_id, None)
    return plan


def _apply_study_settings(config, study):
    """把界面传入的自定义时长/冷却写进配置; 缺项或非法值保持原样。"""
    if not isinstance(study, dict):
        return
    from ulearning.core.schema import ConfigModel

    for kind in ("question", "document", "content"):
        pair = study.get(kind)
        if not isinstance(pair, dict):
            continue
        try:
            low = int(pair.get("min"))
            high = int(pair.get("max"))
        except (TypeError, ValueError):
            continue
        if low < 0 or high < low or high > 3600:
            logger.warning("[优学院] {} 时长范围 {}~{} 非法, 已忽略", kind, low, high)
            continue
        setattr(config.study_time, kind, ConfigModel.StudyTime.MinMaxTime(min=low, max=high))
    try:
        sleep_time = float(study.get("sleep"))
    except (TypeError, ValueError):
        sleep_time = None
    if sleep_time is not None:
        if 0 <= sleep_time <= 120:
            config.sleep_time = sleep_time
        else:
            logger.warning("[优学院] 冷却 {} 秒超出 0-120, 已忽略", sleep_time)


async def run_courseware(config, course_ids, textbook_ids, anti_detection, full_run=False,
                         tiku_config_path=None, study=None, section_ids=None, page_ids=None):
    user_config = config.users[ACTIVE_USER]
    _apply_study_settings(config, study)
    client, course_api, plan = await _prepare_plan(config, course_ids, textbook_ids)
    plan = await _build_tree(course_api, plan)
    plan = _filter_tree(plan, set(section_ids or ()), set(page_ids or ()))
    if not plan:
        raise RuntimeError("配置的课件已全部完成，或目录解析失败。")
    if not any(textbook.chapters for course in plan.values() for textbook in course.textbooks.values()):
        raise RuntimeError("课件目录为空：所选教材没有可用章节，请重新读取课程或更换教材。")

    # 默认模式先用已读到的记录剔除完成页, 只给真正要上报的题拉答案
    if not full_run:
        _prune_complete(plan)
        if not plan:
            raise RuntimeError("配置的课件已全部完成，无需再刷。")

    # 题目答案必须在树上报前补全, 否则 answerList 为空会被平台判定为未作答
    tiku = _load_tiku(tiku_config_path) if tiku_config_path else None
    if tiku is None:
        logger.warning("[优学院] 未配置题库或 AI, 仅使用平台答案; 平台缺失的题目将留空")
    await _fill_answers(course_api, plan, tiku)

    user_config.courses = plan
    config.anti_detection = bool(anti_detection)
    config.save()

    manager = CoursewareManager(username=ACTIVE_USER, config=config, client=client)
    await manager.start_courseware(confirm=False)
    await client.reset_client()
    return {"courses": len(plan), "user": user_config.username}

async def plan_courseware(config, course_ids, textbook_ids):
    """只读取并解析课件树, 不上报任何学习记录。"""
    client, course_api, plan = await _prepare_plan(config, course_ids, textbook_ids)
    plan = await _build_tree(course_api, plan)
    summary = []
    for course in plan.values():
        for textbook in course.textbooks.values():
            for chapter in textbook.chapters.values():
                for section in chapter.sections.values():
                    summary.append({
                        "course": course.course_name, "textbook": textbook.textbook_name,
                        "chapter": chapter.chapter_name, "section": section.section_name,
                        "pages": [
                            {"id": page.page_id, "name": page.page_name, "type": page.page_content_type}
                            for page in section.pages.values()
                        ],
                    })
    await client.reset_client()
    return {"sections": summary, "count": len(summary)}


async def tree_courseware(config, course_ids, textbook_ids):
    """返回完整五层课件树(课程/教材/章/节/页面), 供界面可视化选择。"""
    client, course_api, plan = await _prepare_plan(config, course_ids, textbook_ids)
    plan = await _build_tree(course_api, plan)
    payload = []
    for course in plan.values():
        textbooks = []
        for textbook in course.textbooks.values():
            chapters = []
            for chapter in textbook.chapters.values():
                sections = []
                for section in chapter.sections.values():
                    pages = [
                        {
                            "id": page.page_id, "name": page.page_name,
                            "type": page.page_content_type, "complete": bool(page.is_complete),
                        }
                        for page in section.pages.values()
                    ]
                    sections.append({
                        "id": section.section_id, "name": section.section_name, "pages": pages,
                        "pending": sum(1 for page in pages if not page["complete"]),
                    })
                chapters.append({
                    "id": chapter.chapter_id, "name": chapter.chapter_name, "sections": sections,
                    "pending": sum(item["pending"] for item in sections),
                })
            textbooks.append({
                "id": textbook.textbook_id, "name": textbook.textbook_name, "chapters": chapters,
                "pending": sum(item["pending"] for item in chapters),
            })
        payload.append({
            "id": course.course_id, "name": course.course_name, "textbooks": textbooks,
            "pending": sum(item["pending"] for item in textbooks),
        })
    await client.reset_client()
    return {"courses": payload}


def _run(action, app_dir, payload, tiku_config_path=None):
    config = load_config(app_dir)
    if action == "save":
        apply_account(config, payload.get("site"), payload.get("username"), payload.get("password"))
    elif action in {"courses", "run", "tree", "plan"}:
        if not payload.get("username"):
            # 没有账号直接报可读错误，不要等到 config.users['solo'] 抛 KeyError
            raise ValueError("请填写优学院账号和密码。")
        apply_account(config, payload.get("site"), payload.get("username"), payload.get("password"))
    if action == "save":
        return {"saved": True}
    if action == "courses":
        return asyncio.run(login_and_list_courses(config, app_dir))
    if action == "run":
        return asyncio.run(run_courseware(
            config, set(payload.get("courseIds") or []), set(payload.get("textbookIds") or []),
            bool(payload.get("antiDetection")), bool(payload.get("fullRun")),
            tiku_config_path=tiku_config_path, study=payload.get("study"),
            section_ids=payload.get("sectionIds"), page_ids=payload.get("pageIds"),
        ))
    if action == "plan":
        return asyncio.run(plan_courseware(
            config, set(payload.get("courseIds") or []), set(payload.get("textbookIds") or []),
        ))
    if action == "tree":
        return asyncio.run(tree_courseware(
            config, set(payload.get("courseIds") or []), set(payload.get("textbookIds") or []),
        ))
    raise ValueError(f"未知操作: {action}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # 单机界面的 -c 指向单机 config.ini, 复用它读取 [tiku] 段
    tiku_config_path = None
    for flag in ("-c", "--config"):
        if flag in argv:
            index = argv.index(flag)
            tiku_config_path = argv[index + 1]
            del argv[index:index + 2]
    if not argv:
        raise SystemExit("用法: python -m ulearning <save|courses|run> --payload <json> --output <json>")
    action = argv.pop(0)
    def option(name):
        if name in argv:
            return argv[argv.index(name) + 1]
        return None
    payload_file = option("--payload-file")
    payload = json.loads(Path(payload_file).read_text(encoding="utf-8") if payload_file else option("--payload") or "{}")
    output = option("--output")
    app_dir = option("--app-dir") or os.getcwd()
    try:
        result = _run(action, app_dir, payload, tiku_config_path=tiku_config_path)
        code, body = 0, {"ok": True, "result": result}
    except BaseException as exc:
        logger.exception("[优学院] {} 执行失败", action)
        code, body = 1, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if output:
        Path(output).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
