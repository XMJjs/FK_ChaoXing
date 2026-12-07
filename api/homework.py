# -*- coding: utf-8 -*-
"""作业（homework）自动答题：列表拉取 → 题目解析 → 题库作答 → 保存 / 提交。

与「章节测验」的区别：章节测验（``work-*`` job）挂在课程任务点里、由主流程
``Base.study_work`` 顺带完成；作业走独立的作业中心（作业列表 → 作业详情），
本模块就是这条独立链路，供 Web 工作台与 Windows 单人助手各自调用。

分层（便于单测，全部无隐式全局状态）：

- ``parse_work_list``     把列表页（JSON 或 HTML）解析成 ``HomeworkItem``
- ``parse_submit_response``  解析提交返回（JSON / 纯文本 / 登录失效）
- ``HomeworkClient``      协议层：列表 / 详情 / 提交
- ``HomeworkPlanner``     纯决策：覆盖率 → ``pyFlag``（提交 or 保存）
- ``HomeworkRunner``      编排层：登录态 → 课程 → 作业 → 作答 → 提交 → 汇总

安全默认：``[homework] submit = false`` 时只保存不提交（``pyFlag=1``），
必须先人工确认解析结果再打开提交。
"""

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from loguru import logger

from api.decode import decode_questions_info
from api.ocs_matcher import count_image_options, match_answer
from api.base import (
    expand_answerable_questions,
    match_reading_child_answer,
    unsupported_question_types,
)

__all__ = [
    "HomeworkItem",
    "HomeworkClient",
    "HomeworkPlanner",
    "HomeworkRunner",
    "parse_work_list",
    "parse_submit_response",
    "build_homework_summary",
    "DEFAULT_HOMEWORK_OPTIONS",
    "STATUS_UNDONE",
    "WORK_LIST_ENDPOINTS",
    "WORK_DETAIL_ENDPOINTS",
    "WORK_SUBMIT_URL",
]

# ---------------------------------------------------------------- 端点常量
# 学习通作业中心在不同版本/不同学校部署上存在多个列表入口，这里按顺序尝试，
# 第一个能解析出作业的端点生效，并在日志中记录实际命中的端点，便于线上修正。

WORK_LIST_ENDPOINTS: List[Tuple[str, str]] = [
    ("mooc-ans/getAllWork", "https://mooc1.chaoxing.com/mooc-ans/work/getAllWork"),
    ("mooc-ans/stu-work", "https://mooc1.chaoxing.com/mooc-ans/work/stu-work"),
    ("mooc2/work/list", "https://mooc1.chaoxing.com/mooc2/work/list"),
]

WORK_DETAIL_ENDPOINTS: List[Tuple[str, str]] = [
    ("mooc-ans/api/work", "https://mooc1.chaoxing.com/mooc-ans/api/work"),
    ("mooc-ans/doHomeWorkNew", "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew"),
]

WORK_SUBMIT_URL = "https://mooc1.chaoxing.com/mooc-ans/work/addStudentWorkNewWeb"

STATUS_UNDONE = "未交"
STATUS_DONE = "已交"

# 作业相关默认配置（[homework] 段），与 webapp/config_service.DEFAULT_CONFIG、
# solo_config.HOMEWORK_DEFAULTS 保持一致（scripts/verify_homework.py 会校验）
DEFAULT_HOMEWORK_OPTIONS: Dict[str, Any] = {
    "enabled": True,
    "submit": False,
    "cover_rate": 0.9,
    "max_works": 20,
    "only_undone": True,
    "random_fill": False,
    "delay": 1.0,
}

_SUBMIT_HEADERS = {
    "Host": "mooc1.chaoxing.com",
    "X-Requested-With": "XMLHttpRequest",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36 Edg/129.0.0.0"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Origin": "https://mooc1.chaoxing.com",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?")
_DEADLINE_KEYWORD = re.compile(
    r"(?:截止|结束|deadline)[^\d]{0,12}(" + _DATE_PATTERN.pattern + r")", re.I
)
_WORK_ID_PATTERN = re.compile(r"[?&]workId=(\d+)", re.I)
_JOB_ID_PATTERN = re.compile(r"[?&](?:jobid|originJobId)=(work-[\w-]+)", re.I)


# ---------------------------------------------------------------- 数据模型
@dataclass
class HomeworkItem:
    """一份作业的最小描述。字段来源可能是列表 JSON，也可能是列表页 HTML。"""

    work_id: str
    title: str = ""
    course_id: str = ""
    class_id: str = ""
    cpi: str = ""
    status: str = ""
    deadline: str = ""
    enc: str = ""
    job_id: str = ""
    knowledge_id: str = ""
    ktoken: str = ""
    source: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def is_undone(self) -> bool:
        status = self.status or ""
        if not status:
            return True
        return STATUS_DONE not in status and "已批阅" not in status and "已提交" not in status

    def to_dict(self) -> Dict[str, Any]:
        payload = {
            "work_id": self.work_id,
            "title": self.title,
            "course_id": self.course_id,
            "class_id": self.class_id,
            "status": self.status,
            "deadline": self.deadline,
            "undone": self.is_undone(),
            "source": self.source,
        }
        return payload


# ---------------------------------------------------------------- 解析
def _first(mapping: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return str(mapping[key])
    for key in keys:
        lowered = key.lower()
        for actual, value in mapping.items():
            if str(actual).lower() == lowered and value not in (None, ""):
                return str(value)
    return ""


def _item_from_mapping(raw: Dict[str, Any], course: Optional[Dict[str, Any]] = None,
                       source: str = "json") -> Optional[HomeworkItem]:
    work_id = _first(raw, "workid", "workId", "id", "work_id")
    if not work_id or not work_id.strip().isdigit():
        return None
    course = course or {}
    return HomeworkItem(
        work_id=work_id.strip(),
        title=_first(raw, "workname", "workName", "title", "name"),
        course_id=_first(raw, "courseid", "courseId") or str(course.get("courseId", "")),
        class_id=_first(raw, "classid", "classId", "clazzId") or str(course.get("clazzId", "")),
        cpi=_first(raw, "cpi") or str(course.get("cpi", "")),
        status=_first(raw, "status", "workstatus", "state", "statusname"),
        deadline=_first(raw, "endtime", "endTime", "deadline", "end_time"),
        enc=_first(raw, "enc"),
        job_id=_first(raw, "jobid", "jobId", "originJobId"),
        knowledge_id=_first(raw, "knowledgeid", "knowledgeId"),
        ktoken=_first(raw, "ktoken"),
        source=source,
        extra={k: v for k, v in raw.items() if isinstance(v, (str, int, float, bool))},
    )


def _iter_work_dicts(payload: Any) -> Iterable[Dict[str, Any]]:
    """从各种 JSON 形状里找出「像作业」的 dict 列表。"""
    if isinstance(payload, list):
        for item in payload:
            yield from _iter_work_dicts(item)
        return
    if not isinstance(payload, dict):
        return

    for key in ("data", "list", "works", "workList", "worklist", "rows", "result"):
        value = payload.get(key)
        if isinstance(value, (list, dict)):
            yield from _iter_work_dicts(value)

    if any(str(k).lower() in ("workid", "workname", "workid".lower()) for k in payload.keys()):
        yield payload


def parse_work_list(payload: Any, course: Optional[Dict[str, Any]] = None,
                    source: str = "json") -> List[HomeworkItem]:
    """解析作业列表。

    ``payload`` 支持：dict/list（JSON 接口）、HTML 字符串（列表页）、
    以及 ``{"__html__": "..."}`` 包装。解析不出任何作业时返回空列表。
    """
    items: List[HomeworkItem] = []
    seen = set()

    def push(item: Optional[HomeworkItem]) -> None:
        if item is None or item.work_id in seen:
            return
        seen.add(item.work_id)
        items.append(item)

    if isinstance(payload, str):
        for item in _parse_html_list(payload, course):
            push(item)
        return items

    if isinstance(payload, dict) and "__html__" in payload:
        for item in _parse_html_list(str(payload["__html__"]), course):
            push(item)
        return items

    for raw in _iter_work_dicts(payload):
        push(_item_from_mapping(raw, course, source))

    return items


def _parse_html_list(html: str, course: Optional[Dict[str, Any]] = None) -> List[HomeworkItem]:
    """HTML 列表页兜底解析：找 href 里带 workId= 的链接。

    归属修正：不能无条件向上爬固定层数（表格行会拿到整张表，导致所有行共用第一行
    的状态/截止时间）。这里一直向上，直到父节点里出现**第二个**作业链接为止，
    这样每行只包含自己的文案。
    """
    if not html or "workId=" not in html:
        return []
    soup = BeautifulSoup(html, "lxml")
    items: List[HomeworkItem] = []
    seen = set()

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"]
        match = _WORK_ID_PATTERN.search(href)
        if not match:
            continue
        work_id = match.group(1)
        if work_id in seen:
            continue
        seen.add(work_id)

        container = anchor
        while container.parent is not None and container.parent.name not in ("body", "html"):
            # 终止条件按「不同 workId 的个数」判断：同一行里可能有"作业名"和"查看详情"
            # 两个指向同一份作业的链接，按链接数判断会提前停住并丢掉状态/截止时间
            distinct_ids = {m.group(1) for m in (
                _WORK_ID_PATTERN.search(a.get("href", "")) for a in
                container.parent.find_all("a", href=_WORK_ID_PATTERN)
            ) if m}
            if len(distinct_ids) > 1:
                break
            container = container.parent
        context_text = container.get_text(" ", strip=True)
        job_match = _JOB_ID_PATTERN.search(href)

        items.append(HomeworkItem(
            work_id=work_id,
            title=anchor.get_text(" ", strip=True),
            course_id=str((course or {}).get("courseId", "")),
            class_id=str((course or {}).get("clazzId", "")),
            cpi=str((course or {}).get("cpi", "")),
            status=_guess_status(context_text),
            deadline=_pick_deadline(context_text),
            job_id=job_match.group(1) if job_match else "",
            source="html",
        ))
    return items


def _pick_deadline(text: str) -> str:
    """从一行文案里取「截止时间」。

    一行里通常同时出现「发布：…」和「截止：…」，直接取第一个日期会拿到发布时间，
    所以先按关键字定位；没有关键字时退化为取最后一个日期（列表里截止时间通常在后）。
    """
    keyword = _DEADLINE_KEYWORD.search(text or "")
    if keyword:
        return keyword.group(1)
    matches = list(_DATE_PATTERN.finditer(text or ""))
    return matches[-1].group(0) if matches else ""


def _guess_status(text: str) -> str:
    for keyword in ("未交", "待交", "已交", "已提交", "待批阅", "已批阅", "已完成"):
        if keyword in text:
            return keyword
    return ""


def parse_submit_response(text: str, status_code: int = 200) -> Tuple[bool, str]:
    """解析提交返回。

    学习通作业提交返回有三种形态：``{"status": true, "msg": "..."}`` 的 JSON、
    ``success``/``error`` 纯文本、以及登录失效时返回的 HTML 登录页。
    """
    if status_code != 200:
        return False, f"HTTP {status_code}"

    raw = (text or "").strip()
    if not raw:
        return False, "空响应"

    lowered = raw.lower()
    if "passport2" in lowered or "用户登录" in raw or "请登录" in raw:
        return False, "登录状态已失效，请重新登录后再试"

    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        payload = None

    if isinstance(payload, dict):
        flag = payload.get("status")
        if isinstance(flag, bool):
            return flag, str(payload.get("msg") or payload.get("message") or "")
        if isinstance(flag, int):  # 部分部署返回 {"status": 1} / {"status": 0}
            return bool(flag), str(payload.get("msg") or payload.get("message") or "")
        if isinstance(flag, str):
            ok = flag.strip().lower() in ("true", "1", "success", "ok")
            return ok, str(payload.get("msg") or payload.get("message") or "")
        if payload.get("success") is True:
            return True, str(payload.get("msg") or "")
        return False, raw[:200]

    if "success" in lowered or '"true"' in lowered:
        return True, raw[:200]
    if "error" in lowered or "fail" in lowered:
        return False, raw[:200]
    return False, raw[:200]


# ---------------------------------------------------------------- 表单
def build_form_payload(questions: Dict[str, Any]) -> Dict[str, Any]:
    """把带答案的 questions 转成提交表单。

    优先复用 ``api.base.build_work_submit_form``（与章节测验提交保持完全一致，
    含填空题 ``answerEditor{id}{i}`` / ``tiankongsize{id}`` 的写法）；
    base 不可用时退化为本地实现。
    """
    try:
        from api.base import build_work_submit_form

        return build_work_submit_form(questions)
    except Exception:  # pragma: no cover - 仅在极简环境触发
        payload = {k: v for k, v in questions.items() if k != "questions"}
        save_only = str(payload.get("pyFlag", "")) == "1"
        for question in questions.get("questions", []):
            qid = str(question.get("id", ""))
            if not qid:
                continue
            answer_field = question.get("answerField", {})
            answer = answer_field.get(f"answer{qid}", "")
            if save_only and question.get(f"answerSource{qid}", "") != "cover":
                answer = ""
            payload[f"answertype{qid}"] = answer_field.get(f"answertype{qid}", "")
            payload[f"answer{qid}"] = answer
        return payload


# ---------------------------------------------------------------- 决策
class HomeworkPlanner:
    """纯决策层：覆盖率与开关 → ``pyFlag``（"" 提交 / "1" 仅保存）。"""

    @staticmethod
    def decide_py_flag(cover_rate: float, cover_threshold: float, allow_submit: bool) -> str:
        if not allow_submit:
            return "1"
        if cover_rate >= max(0.0, min(1.0, cover_threshold)):
            return ""
        return "1"

    @staticmethod
    def normalize_options(options: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = dict(DEFAULT_HOMEWORK_OPTIONS)
        for key, value in (options or {}).items():
            if key not in merged:
                continue
            if isinstance(merged[key], bool):
                merged[key] = value if isinstance(value, bool) else str(value).strip().lower() in (
                    "1", "true", "yes", "on")
            elif isinstance(merged[key], int):
                try:
                    merged[key] = int(float(value))
                except (TypeError, ValueError):
                    pass
            elif isinstance(merged[key], float):
                try:
                    merged[key] = float(value)
                except (TypeError, ValueError):
                    pass
        return merged


# ---------------------------------------------------------------- 协议层
class HomeworkClient:
    """作业协议层。``session`` 复用主流程的 ``SessionManager`` 会话。"""

    def __init__(self, session=None, get_session: Optional[Callable[[], Any]] = None):
        self._session = session
        self._get_session = get_session
        # 最近一次列表失败原因（登录失效 / 网络错误 / 全部端点不可用），
        # 供 CLI 与 Web 区分「确实没有作业」和「查询失败」。
        self.last_error = ""

    @property
    def session(self):
        if self._session is None:
            if self._get_session is not None:
                self._session = self._get_session()
            else:
                from api.base import SessionManager

                self._session = SessionManager.get_session()
        return self._session

    # ---- 列表 ----
    def list_for_course(self, course: Dict[str, Any]) -> List[HomeworkItem]:
        params = {
            "courseId": course.get("courseId", ""),
            "classId": course.get("clazzId", ""),
            "cpi": course.get("cpi", ""),
            "ut": "s",
            "mooc2": "1",
            "api": "1",
            "isdisplaytable": "2",
        }
        last_error = ""
        for name, url in WORK_LIST_ENDPOINTS:
            try:
                response = self.session.get(url, params=params, timeout=20)
            except Exception as exc:  # 网络异常继续试下一个端点
                last_error = f"{name}: {type(exc).__name__}"
                continue

            if response.status_code != 200:
                last_error = f"{name}: HTTP {response.status_code}"
                continue

            text = response.text or ""
            if "passport2" in text.lower():
                self.last_error = "登录状态已失效，请重新登录后再试"
                logger.warning("作业列表接口返回登录页，登录状态已失效")
                return []
            payload: Any = text
            try:
                payload = json.loads(text)
            except (ValueError, TypeError):
                payload = text

            items = parse_work_list(payload, course, source=name)
            if items:
                logger.info(f"作业列表命中端点 {name}，共 {len(items)} 份")
                self.last_error = ""
                return items

        if last_error:
            logger.warning(f"作业列表未解析到内容（{last_error}）")
            self.last_error = f"作业列表查询失败：{last_error}"
        else:
            logger.info("作业列表为空（该课程可能没有作业）")
            self.last_error = ""
        return []

    def list_all(self, courses: Sequence[Dict[str, Any]],
                 delay: float = 0.2) -> List[Tuple[Dict[str, Any], HomeworkItem]]:
        results: List[Tuple[Dict[str, Any], HomeworkItem]] = []
        for course in courses:
            for item in self.list_for_course(course):
                if not item.course_id:
                    item.course_id = str(course.get("courseId", ""))
                if not item.class_id:
                    item.class_id = str(course.get("clazzId", ""))
                results.append((course, item))
            if delay:
                time.sleep(delay)
        return results

    # ---- 详情 ----
    def fetch_detail(self, item: HomeworkItem) -> Dict[str, Any]:
        base_params = {
            "api": "1",
            "workId": item.work_id,
            "jobid": item.job_id or f"work-{item.work_id}",
            "originJobId": item.job_id or f"work-{item.work_id}",
            "needRedirect": "true",
            "skipHeader": "true",
            "ut": "s",
            "clazzId": item.class_id,
            "courseId": item.course_id,
            "courseid": item.course_id,
            "knowledgeid": item.knowledge_id,
            "ktoken": item.ktoken,
            "cpi": item.cpi,
            "enc": item.enc,
            "type": "",
            "mooc2": "1",
        }

        last_error = ""
        for name, url in WORK_DETAIL_ENDPOINTS:
            params = {k: v for k, v in base_params.items() if v not in ("", None)}
            try:
                response = self.session.get(url, params=params, timeout=20)
            except Exception as exc:
                last_error = f"{name}: {type(exc).__name__}"
                continue

            if response.status_code != 200:
                last_error = f"{name}: HTTP {response.status_code}"
                continue

            text = response.text or ""
            if "教师未创建完成该测验" in text:
                raise PermissionError("教师未创建完成该作业")
            if "passport2" in text.lower():
                raise PermissionError("登录状态已失效，请重新登录")

            questions = decode_questions_info(text)
            if questions.get("questions"):
                item.enc = params.get("enc", item.enc)
                logger.info(f"作业详情命中端点 {name}，{len(questions['questions'])} 题")
                return questions

            last_error = f"{name}: 未解析到题目"

        raise RuntimeError(f"获取作业详情失败（{last_error or '未知原因'}）")

    # ---- 提交 ----
    def submit(self, item: HomeworkItem, questions: Dict[str, Any]) -> Dict[str, Any]:
        payload = build_form_payload(questions)
        headers = dict(_SUBMIT_HEADERS)
        referer_pairs = [
            (key, value) for key, value in (
                ("courseId", item.course_id),
                ("workId", item.work_id),
                ("api", "1"),
                ("knowledgeid", item.knowledge_id),
                ("classId", item.class_id),
                ("jobid", item.job_id or f"work-{item.work_id}"),
                ("type", ""),
                ("isphone", "false"),
                ("submit", "false"),
                ("enc", item.enc),
                ("cpi", item.cpi),
                ("mooc2", "1"),
                ("skipHeader", "true"),
            ) if value not in ("", None)
        ]
        headers["Referer"] = (
            "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?"
            + urlencode(referer_pairs)
        )

        response = self.session.post(WORK_SUBMIT_URL, data=payload, headers=headers, timeout=30)
        ok, message = parse_submit_response(response.text or "", response.status_code)
        if not ok:
            logger.warning(f"作业提交未成功：{message}")
        else:
            logger.info(f"作业提交成功：{message or 'ok'}")
        return {"ok": ok, "message": message, "status_code": response.status_code}


# ---------------------------------------------------------------- 编排层
class HomeworkRunner:
    """把「课程 → 作业 → 作答 → 保存/提交」串起来，输出可序列化汇总。"""

    def __init__(self, chaoxing=None, tiku=None, client: Optional[HomeworkClient] = None,
                 options: Optional[Dict[str, Any]] = None):
        self.chaoxing = chaoxing
        self.tiku = tiku
        self.client = client or HomeworkClient()
        self.options = HomeworkPlanner.normalize_options(options)
        # 最近一次 _fill_questions 的图片题统计（作答汇总要用）
        self.last_stats: Dict[str, int] = {
            "image_questions": 0, "image_options": 0, "image_skipped": 0,
        }

    # ---- 内部 ----
    def _fill_questions(self, questions: Dict[str, Any]) -> Tuple[int, int]:
        """题库作答 + 落位，返回 (命中数, 可作答总数)。

        与 ``Chaoxing.study_work()`` 共用三件事：``expand_answerable_questions``
        展开阅读子题、``match_reading_child_answer`` 落位子题、提交时由
        ``build_work_submit_form`` → ``_build_reading_answer`` 按 ``item_id`` 聚合父题。
        覆盖率按**小题**计算（阅读父题本身不计分）。

        统计写进 ``self.last_stats``；``query_failed`` / ``unsupported`` / ``missing_reading``
        由 ``answer_one`` 决定「是否写入答卷」「是否允许正式提交」。
        """
        items = questions.get("questions") or []
        stats: Dict[str, Any] = {
            "image_questions": 0, "image_options": 0, "image_skipped": 0,
            "reading_questions": 0, "reading_children": 0, "missing_reading": 0,
            "filled": 0, "query_failed": False, "unsupported": [],
            "missing_image": 0,
        }
        self.last_stats = stats

        if questions.get("read_only_review"):
            stats["unsupported"] = ["read_only_review"]
            return 0, 0

        unsupported = unsupported_question_types(items)
        if unsupported:
            stats["unsupported"] = sorted(set(unsupported))
            logger.warning(f"作业含不支持的题目结构 {stats['unsupported']}，未作答")
            return 0, 0

        for question in items:
            if question.get("type") == "reading":
                stats["reading_questions"] += 1
                stats["reading_children"] += len(question.get("children") or [])

        # 阅读父题只有 children、没有 title，必须展开成小题再查题库
        answerable = expand_answerable_questions(items)
        total = len(answerable)

        for question in answerable:
            images = question.get("images") or {}
            stem_images = int(images.get("stem") or 0)
            option_images = int(images.get("options") or 0)
            if not option_images:
                # 阅读子题没有 decode 的 images 元数据，用占位标记兜底
                option_images = count_image_options(question.get("options"))
            if question.get("content_parts") or stem_images or option_images:
                stats["image_questions"] += 1
            stats["image_options"] += option_images

        if total == 0:
            return 0, 0

        raw_answers: List[Any] = [None] * total
        if self.tiku is not None and not getattr(self.tiku, "DISABLE", False):
            try:
                raw_answers = self.tiku.query_all(answerable)
            except Exception as exc:
                # 查询异常时不写空答卷（避免用空答案覆盖平台草稿）
                stats["query_failed"] = True
                logger.warning(f"题库查询失败，本次不写入答卷：{type(exc).__name__}: {exc}")
                return 0, total
        if not isinstance(raw_answers, list) or len(raw_answers) != total:
            raw_answers = list(raw_answers or []) + [None] * total
            raw_answers = raw_answers[:total]

        true_list = getattr(self.tiku, "true_list", []) if self.tiku is not None else []
        false_list = getattr(self.tiku, "false_list", []) if self.tiku is not None else []
        hit = 0
        uses_ai = getattr(self.tiku, "uses_ai", False) is True
        for question, response in zip(answerable, raw_answers):
            qid = str(question.get("id", ""))
            is_child = "item_id" in question
            images = question.get("images") or {}
            is_image = bool(question.get("content_parts") or images.get("stem")
                            or images.get("options") or count_image_options(question.get("options")))
            if is_child:
                answer = match_reading_child_answer(question, response, true_list, false_list)
            else:
                answer = match_answer(question.get("type", ""), question.get("options", ""), response)

            if answer:
                hit += 1
                stats["filled"] += 1
                question["answerField"][f"answer{qid}"] = answer
                question[f"answerSource{qid}"] = "cover"
                continue

            if self.options.get("random_fill") and not (is_child or is_image or uses_ai):
                from api.base import random_answer

                filled = random_answer(question.get("options", ""), question.get("type", ""))
                question["answerField"][f"answer{qid}"] = filled
                question[f"answerSource{qid}"] = "random"
                if filled:
                    stats["filled"] += 1
                logger.info(f"未命中，随机作答：{str(question.get('title', ''))[:30]}")
                continue

            question["answerField"][f"answer{qid}"] = ""
            question[f"answerSource{qid}"] = "empty"
            if uses_ai:
                stats["missing_ai"] = True
            if is_image:
                stats["missing_image"] += 1
                stats["image_skipped"] += 1
            if is_child:
                # 阅读子题缺答：整份作业只保存、不自动正式提交
                stats["missing_reading"] += 1
                logger.info(f"阅读小题未命中：{str(question.get('title', ''))[-30:]}")

        return hit, total

    def answer_one(self, item: HomeworkItem, submit: Optional[bool] = None) -> Dict[str, Any]:
        """对单份作业作答。返回 ``{item, ok, total, hit, cover_rate, py_flag, saved, error}``。"""
        result: Dict[str, Any] = {
            "work_id": item.work_id,
            "title": item.title,
            "ok": False,
            "total": 0,
            "hit": 0,
            "cover_rate": 0.0,
            "py_flag": "1",
            "submitted": False,
            "error": "",
        }

        try:
            questions = self.client.fetch_detail(item)
        except PermissionError as exc:
            result["error"] = str(exc)
            return result
        except Exception as exc:
            result["error"] = f"获取题目失败：{type(exc).__name__}: {exc}"
            return result

        hit, total = self._fill_questions(questions)
        stats = getattr(self, "last_stats", {}) or {}
        result.update(total=total, hit=hit,
                      image_questions=stats.get("image_questions", 0),
                      image_options=stats.get("image_options", 0),
                      image_skipped=stats.get("image_skipped", 0),
                      reading_questions=stats.get("reading_questions", 0),
                      reading_children=stats.get("reading_children", 0),
                      missing_reading=stats.get("missing_reading", 0))

        # 以下三种情况一律**不写答卷**：平台只给回顾页、题组结构无法识别、题库查询失败
        if stats.get("unsupported"):
            result["error"] = (
                "题目结构无法安全作答（" + ", ".join(stats["unsupported"]) + "），未写入答卷"
            )
            return result
        if stats.get("query_failed"):
            result["error"] = "题库查询失败，未写入答卷（避免空草稿覆盖平台记录）"
            return result
        if total and not stats.get("filled"):
            # 一份答案都没填上（含 random_fill 对阅读小题不生效的情况）就不要写卷
            result["error"] = "题库没有命中任何题目，未写入答卷（避免空草稿覆盖平台记录）"
            return result
        if total == 0:
            result["error"] = "该作业没有可作答的题目"
            return result

        cover_rate = hit / total
        allow_submit = self.options["submit"] if submit is None else bool(submit)
        if stats.get("missing_reading") or stats.get("missing_image") or stats.get("missing_ai"):
            allow_submit = False
            logger.info("部分 AI、阅读理解或图片题没有匹配到答案，本次只保存不提交")
        py_flag = HomeworkPlanner.decide_py_flag(
            cover_rate, float(self.options["cover_rate"]), allow_submit
        )
        questions["pyFlag"] = py_flag

        result.update(cover_rate=cover_rate, py_flag=py_flag)
        logger.info(
            f"作业[{item.title or item.work_id}] 覆盖率 {cover_rate * 100:.0f}%"
            f"（{hit}/{total}），模式={'提交' if py_flag == '' else '仅保存'}"
        )

        try:
            submitted = self.client.submit(item, questions)
        except Exception as exc:
            result["error"] = f"提交失败：{type(exc).__name__}: {exc}"
            return result

        result["ok"] = bool(submitted.get("ok"))
        result["submitted"] = py_flag == ""
        if not result["ok"]:
            result["error"] = submitted.get("message", "") or "提交接口返回失败"
        return result

    def run(self, courses: Sequence[Dict[str, Any]],
            submit: Optional[bool] = None,
            work_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """批量作答。``work_ids`` 非空时只处理指定作业。"""
        selected = self.select_targets(courses, work_ids)

        summary: Dict[str, Any] = {
            "ok": True,
            "total_works": len(selected),
            "succeeded": 0,
            "saved_only": 0,
            "failed": 0,
            "image_questions": 0,
            "image_options": 0,
            "image_skipped": 0,
            "reading_questions": 0,
            "reading_children": 0,
            "missing_reading": 0,
            "results": [],
            "error": "",
        }
        for index, (_course, item) in enumerate(selected):
            outcome = self.answer_one(item, submit=submit)
            summary["results"].append(outcome)
            for key in ("image_questions", "image_options", "image_skipped",
                        "reading_questions", "reading_children", "missing_reading"):
                summary[key] += int(outcome.get(key) or 0)
            if outcome["ok"]:
                summary["succeeded"] += 1
                if outcome["submitted"] is False:
                    summary["saved_only"] += 1
            else:
                summary["failed"] += 1
            if index + 1 < len(selected) and float(self.options["delay"] or 0) > 0:
                time.sleep(float(self.options["delay"]))
        return summary

    def select_targets(self, courses: Sequence[Dict[str, Any]],
                       work_ids: Optional[Sequence[str]] = None
                       ) -> List[Tuple[Dict[str, Any], HomeworkItem]]:
        """按「只未交 / 指定 work_id / 单次上限」筛出要处理的作业。

        正式作答（``run``）与解析自检（CLI ``--dry-run``）共用同一套筛选，
        避免自检绕过 ``only_undone`` / ``max_works`` / ``--work-id``。
        """
        pairs = self.client.list_all(courses)
        selected = [pair for pair in pairs if pair[1].is_undone() or not self.options["only_undone"]]
        if work_ids:
            wanted = {str(wid) for wid in work_ids}
            selected = [pair for pair in selected if pair[1].work_id in wanted]
        return selected[: int(self.options["max_works"])]


def build_homework_summary(items: Sequence[HomeworkItem],
                           courses: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """给前端用的列表投影（附带课程名，便于按课程分组展示）。"""
    courses = courses or {}
    payload = []
    for item in items:
        data = item.to_dict()
        course = courses.get(item.course_id) or {}
        data["course_name"] = str(course.get("title", "") or "")
        payload.append(data)
    return payload
