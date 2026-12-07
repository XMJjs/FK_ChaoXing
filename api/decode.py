# -*- coding: utf-8 -*-
"""
超星学习通数据解析模块

该模块负责解析超星学习通平台的课程、章节、任务点等各种数据，
并转换为程序内部使用的结构化数据格式。
"""
import json
import re
from typing import List, Dict, Tuple, Any, Optional

from bs4 import BeautifulSoup, NavigableString

from api.font_decoder import FontDecoder
from api.logger import logger

# 题干/选项里的图片统一替换成这个标记：既保留「这里有图」的信息，又不把
# <img src="...">/长 URL 带进题库查询、缓存键和相似度计算（图片无法文本比对）。
IMAGE_MARKER = "[图片]"


def decode_course_list(html_text: str) -> List[Dict[str, str]]:
    """
    解析课程列表页面，提取课程信息

    Args:
        html_text: 课程列表页面的HTML内容

    Returns:
        课程信息列表，每个课程包含id、title、teacher等信息
    """
    logger.trace("开始解码课程列表...")
    soup = BeautifulSoup(html_text, "lxml")
    raw_courses = soup.select("div.course")
    course_list = []

    for course in raw_courses:
        # 跳过未开放课程
        if course.select_one("a.not-open-tip") or course.select_one("div.not-open-tip"):
            continue

        course_detail = {
            "id": course.attrs["id"],
            "info": course.attrs["info"],
            "roleid": course.attrs["roleid"],
            "clazzId": course.select_one("input.clazzId").attrs["value"],
            "courseId": course.select_one("input.courseId").attrs["value"],
            "cpi": re.findall(r"cpi=(.*?)&", course.select_one("a").attrs["href"])[0],
            "title": course.select_one("span.course-name").attrs["title"],
            "desc": course.select_one("p.margint10").attrs["title"] if course.select_one("p.margint10") else "",
            "teacher": course.select_one("p.color3").attrs["title"]
        }
        course_list.append(course_detail)

    return course_list


def decode_course_folder(html_text: str) -> List[Dict[str, str]]:
    """
    解析二级课程列表页面，提取文件夹信息

    Args:
        html_text: 二级课程列表页面的HTML内容

    Returns:
        课程文件夹信息列表
    """
    logger.trace("开始解码二级课程列表...")
    soup = BeautifulSoup(html_text, "lxml")
    raw_courses = soup.select("ul.file-list>li")
    course_folder_list = []

    for course in raw_courses:
        if not course.attrs.get("fileid"):
            continue

        course_folder_detail = {
            "id": course.attrs["fileid"],
            "rename": course.select_one("input.rename-input").attrs["value"]
        }
        course_folder_list.append(course_folder_detail)

    return course_folder_list


def decode_course_point(html_text: str) -> Dict[str, Any]:
    """
    解析章节列表页面，提取章节点信息

    Args:
        html_text: 章节列表页面的HTML内容

    Returns:
        章节信息字典，包含是否锁定状态和章节点列表
    """
    logger.trace("开始解码章节列表...")
    soup = BeautifulSoup(html_text, "lxml")
    course_point = {
        "hasLocked": False,  # 用于判断该课程任务是否是需要解锁
        "points": [],
    }

    for chapter_unit in soup.find_all("div", class_="chapter_unit"):
        points = _extract_points_from_chapter(chapter_unit)
        # 检查是否有锁定内容
        for point in points:
            if point.get("need_unlock", False):
                course_point["hasLocked"] = True

        course_point["points"].extend(points)

    return course_point


def _extract_points_from_chapter(chapter_unit) -> List[Dict[str, Any]]:
    """
    从章节单元中提取章节点信息

    Args:
        chapter_unit: BeautifulSoup对象，表示一个章节单元

    Returns:
        章节点信息列表
    """
    point_list = []
    raw_points = chapter_unit.find_all("li")

    for raw_point in raw_points:
        point = raw_point.div
        if "id" not in point.attrs:
            continue

        point_id = re.findall(r"^cur(\d{1,20})$", point.attrs["id"])[0]
        point_title = point.select_one("a.clicktitle").text.replace("\n", "").strip()

        # 提取任务数量
        job_count = 1  # 默认为1
        need_unlock = False
        if point.select_one("input.knowledgeJobCount"):
            job_count = point.select_one("input.knowledgeJobCount").attrs["value"]
        elif point.select_one("span.bntHoverTips") and "解锁" in point.select_one("span.bntHoverTips").text:
            need_unlock = True

        # 判断是否已完成
        is_finished = False
        if point.select_one("span.bntHoverTips") and "已完成" in point.select_one("span.bntHoverTips").text:
            is_finished = True

        point_detail = {
            "id": point_id,
            "title": point_title,
            "jobCount": job_count,
            "has_finished": is_finished,
            "need_unlock": need_unlock
        }
        point_list.append(point_detail)

    return point_list


def decode_course_card(
        html_text: str,
        include_completed_videos: bool = False,
        force_video_time: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    解析任务点列表页面，提取任务点信息

    Args:
        html_text: 任务点列表页面的HTML内容

    Returns:
        任务点列表和任务信息的元组
    """
    logger.trace("开始解码任务点列表...")

    # 检查章节是否未开放
    if "章节未开放" in html_text:
        return [], {"notOpen": True}

    # 提取mArg参数
    temp = re.findall(r"mArg=\{(.*?)\};", html_text.replace(" ", ""))
    if not temp:
        return [], {}

    # 解析JSON数据
    cards_data = json.loads("{" + temp[0] + "}")

    if not cards_data:
        return [], {}

    # 提取任务信息
    job_info = _extract_job_info(cards_data)

    # 处理所有附件任务
    cards = cards_data.get("attachments", [])
    job_list = _process_attachment_cards(
        cards,
        include_completed_videos=include_completed_videos,
        force_video_time=force_video_time,
    )

    return job_list, job_info


def _extract_job_info(cards_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    从卡片数据中提取任务基本信息

    Args:
        cards_data: 卡片数据字典

    Returns:
        任务基本信息字典
    """
    defaults = cards_data.get("defaults", {})
    if not defaults:
        return {}

    return {
        "ktoken": defaults.get("ktoken", ""),
        "mtEnc": defaults.get("mtEnc", ""),
        "reportTimeInterval": defaults.get("reportTimeInterval", 60),
        "defenc": defaults.get("defenc", ""),
        "cardid": defaults.get("cardid", ""),
        "cpi": defaults.get("cpi", ""),
        "qnenc": defaults.get("qnenc", ""),
        "knowledgeid": defaults.get("knowledgeid", "")
    }


def _process_attachment_cards(
        cards: List[Dict[str, Any]],
        include_completed_videos: bool = False,
        force_video_time: bool = False,
) -> List[Dict[str, Any]]:
    """
    处理所有附件任务卡片，强化直播任务识别逻辑

    Args:
        cards: 附件任务卡片列表

    Returns:
        处理后的任务列表
    """
    job_list = []

    for index, card in enumerate(cards):
        card_type = card.get("type", "").lower()
        property_data = card.get("property", {}) or {}
        prop_type = property_data.get("type", "").lower()
        resource_type = property_data.get("resourceType", "").lower()
        prop_module = property_data.get("module", "").lower()

        # 直播任务可能使用 video 类型，因此先用多个特征排除直播，避免误报为普通视频。
        is_live = (
                "live" in card_type
                or "live" in prop_type
                or "live" in resource_type
                or "livestream" in card_type
                or property_data.get("liveId") is not None
                or property_data.get("streamName") is not None
                or property_data.get("vdoid") is not None
        )
        is_audio_or_video = (
            card_type in {"video", "audio"}
            or prop_module in {"insertvideo", "insertaudio"}
            or prop_type in {".mp4", ".mp3", "video", "audio"}
        )
        replay_media = (
            (
                force_video_time and is_audio_or_video
                or include_completed_videos and card_type == "video"
            )
            and not is_live
        )

        if card_type == "video" and not is_live:
            video_name = property_data.get("name") or property_data.get("title") or "未命名视频"
            if card.get("isPassed", False):
                if replay_media:
                    logger.info(f"视频已观看，将从头重新观看：{video_name}")
                else:
                    logger.info(f"视频已观看：{video_name}")
            else:
                if replay_media:
                    logger.info(f"视频将从头观看：{video_name}")
                else:
                    logger.info(f"视频未观看，将开始观看：{video_name}")

        # 跳过已通过的任务
        replay_completed_video = replay_media
        if card.get("isPassed", False) and not replay_completed_video:
            continue

        # 部分未完成视频没有job字段，仍需进入下面的视频任务处理。
        # 其他无job字段的特殊卡片继续按原逻辑尝试识别为阅读任务。
        if card.get("job") is None and card_type != "video":
            if replay_media:
                if "otherInfo" in card:
                    card["otherInfo"] = card["otherInfo"].split("&")[0]
                media_job = _process_video_task(card)
                if media_job:
                    job_list.append(media_job)
                continue
            # 尝试识别阅读任务
            read_job = _process_read_task(card)
            if read_job:
                job_list.append(read_job)
            continue

        # 一开始就把超星api的屎山处理掉，不要用一个屎山行为掩盖另一个屎山 (指根据otherInfo中是否有courseId决定url拼接方式😂)
        # 清理otherInfo字段中的无效参数，这里优化了一下(保留了作者原来的注释TAT）
        if "otherInfo" in card:
            logger.trace("Fixing other info...")
            card["otherInfo"] = card["otherInfo"].split("&")[0]
            logger.trace(f"New info: {card['otherInfo']}")

        # 根据任务类型处理
        if is_live:
            live_job = _process_live_task(card)
            if live_job:
                job_list.append(live_job)
        elif card_type == "video" or (replay_media and is_audio_or_video):
            video_job = _process_video_task(card)
            if video_job:
                job_list.append(video_job)
        elif card_type == "document":
            doc_job = _process_document_task(card)
            if doc_job:
                job_list.append(doc_job)
        elif card_type == "workid":
            work_job = _process_work_task(card)
            if work_job:
                job_list.append(work_job)
        else:
            logger.warning(f"Unknown card type: {card_type}")
            logger.warning(card)

    return job_list


def _process_live_task(card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理直播类型任务，提取所有必要参数"""
    try:
        property_data = card.get("property", {})
        return {
            "type": "live",
            "jobid": card.get("jobid", str(card.get("id", ""))),  # 兼容不同格式的任务ID
            "name": property_data.get("title", property_data.get("name", "未知直播")),
            "otherinfo": card.get("otherInfo", ""),
            "property": property_data,  # 保留完整属性用于后续处理
            "mid": card.get("mid", ""),
            "objectid": card.get("objectId", ""),
            "aid": card.get("aid", ""),
            # 补充直播特有标识
            "liveId": property_data.get("liveId"),
            "streamName": property_data.get("streamName")
        }
    except Exception as e:
        logger.error(f"解析直播任务失败: {str(e)}, 任务数据: {str(card)[:200]}")
        return None


def _process_read_task(card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理阅读类型任务"""
    if not (card.get("type") == "read" and not card.get("property", {}).get("read", False)):
        return None

    return {
        "title": card.get("property", {}).get("title", ""),
        "type": "read",
        "id": card.get("property", {}).get("id", ""),
        "jobid": card.get("jobid", ""),
        "jtoken": card.get("jtoken", ""),
        "mid": card.get("mid", ""),
        "otherinfo": card.get("otherInfo", ""),
        "enc": card.get("enc", ""),
        "aid": card.get("aid", "")
    }


def _process_video_task(card: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理视频类型任务"""
    try:
        property_data = card.get("property", {}) or {}
        mid = card.get("mid") or property_data.get("mid")
        objectid = (
            card.get("objectId")
            or card.get("objectid")
            or property_data.get("objectid")
            or property_data.get("objectId")
            or ""
        )
        if not mid or not objectid:
            logger.warning("出现转码失败视频，已跳过...")
            return None
        jobid = card.get("jobid") or property_data.get("jobid") or property_data.get("_jobid", "")
        return {
            "type": "video",
            "jobid": jobid,
            "is_task": bool(card["job"]) if "job" in card else bool(jobid),
            "media_type": (
                "Audio" if card.get("type", "").lower() == "audio"
                or property_data.get("module", "").lower() == "insertaudio"
                or property_data.get("type", "").lower() in {"audio", ".mp3"}
                else "Video"
            ),
            "name": property_data.get("name", ""),
            "otherinfo": card.get("otherInfo", ""),
            "mid": mid,
            "objectid": objectid,
            "aid": card.get("aid", ""),
            "playTime": card.get("playTime", 0),
            "rt": property_data.get("rt", ""),
            "attDuration": card.get("attDuration", ""),
            "attDurationEnc": card.get("attDurationEnc", ""),
            "videoFaceCaptureEnc": card.get("videoFaceCaptureEnc", ""),
        }
    except KeyError:
        logger.warning("出现转码失败视频，已跳过...")
        return None


def _process_document_task(card: Dict[str, Any]) -> Dict[str, Any]:
    """处理文档类型任务"""
    return {
        "type": "document",
        "jobid": card.get("jobid", ""),
        "otherinfo": card.get("otherInfo", ""),
        "jtoken": card.get("jtoken", ""),
        "mid": card.get("mid", ""),
        "enc": card.get("enc", ""),
        "aid": card.get("aid", ""),
        "objectid": card.get("property", {}).get("objectid", "")
    }


def _process_work_task(card: Dict[str, Any]) -> Dict[str, Any]:
    """处理作业类型任务"""
    return {
        "type": "workid",
        "jobid": card.get("jobid", ""),
        "otherinfo": card.get("otherInfo", ""),
        "mid": card.get("mid", ""),
        "enc": card.get("enc", ""),
        "aid": card.get("aid", "")
    }


def decode_questions_info(html_content: str) -> Dict[str, Any]:
    """
    解析题目信息，提取表单数据和问题列表

    Args:
        html_content: 题目页面HTML内容

    Returns:
        包含表单数据和问题列表的字典
    """
    soup = BeautifulSoup(html_content, "lxml")
    form_tag = soup.find("form")
    question_tags = form_tag.find_all("div", class_="singleQuesId") if form_tag else []
    # 回顾页每道题各有一个展示用表单，并没有包住题目的答题表单。
    if not question_tags and soup.select_one(".singleQuesId .readCompreHensionItem .myAnswerBx"):
        if not soup.select_one("form .singleQuesId"):
            return {"questions": [], "read_only_review": True}
    if form_tag is None:
        return {"questions": []}

    form_data = _extract_form_data(soup)

    # 检查是否存在字体加密
    has_font_encryption = bool(soup.find("style", id="cxSecretStyle"))
    font_decoder = None

    if has_font_encryption:
        font_decoder = FontDecoder(html_content)
    else:
        logger.warning("未找到字体文件，可能是未加密的题目不进行解密")

    # 处理所有问题
    questions = []
    for div_tag in question_tags:
        question = _process_question(div_tag, font_decoder)
        if question:
            questions.append(question)

    # 更新表单数据
    form_data["questions"] = questions
    form_data["answerwqbid"] = ",".join([q["id"] for q in questions]) + ","

    return form_data


def _extract_form_data(soup: BeautifulSoup) -> Dict[str, Any]:
    """从BeautifulSoup对象中提取表单数据"""
    form_data = {}
    form_tag = soup.find("form")

    if not form_tag:
        return form_data

    # 提取所有非答案字段的input
    for input_tag in form_tag.find_all("input"):
        if input_tag.find_parent(class_="readCompreHensionItem"):
            continue
        name_attr = input_tag.attrs.get("name")
        if name_attr is None:
            continue

        if isinstance(name_attr, list):
            name_str = str(name_attr[0]) if name_attr else ""
        else:
            name_str = str(name_attr)

        if not name_str or "answer" in name_str:
            continue

        val_attr = input_tag.attrs.get("value", "")
        if isinstance(val_attr, list):
            val_str = "".join(str(v) for v in val_attr)
        else:
            val_str = str(val_attr)

        form_data[name_str] = val_str

    return form_data


def _process_question(div_tag, font_decoder=None) -> Dict[str, Any]:
    """处理单个问题"""
    # 提取问题ID和题目类型
    question_id = div_tag.attrs.get("data", "")
    grouped = div_tag.find("div", class_="singleQuesId") is not None
    type_tag = div_tag.find("div", class_="TiMu")
    q_type_code = ""
    if type_tag is not None and type_tag.find_parent("div", class_="singleQuesId") is div_tag:
        q_type_code = type_tag.get("data", "")
    if q_type_code == "15" or div_tag.select_one(".readCompreHensionItem"):
        return _process_reading_question(div_tag, question_id, q_type_code, font_decoder)
    q_type = _get_question_type(q_type_code)
    if grouped or not question_id:
        # 父题容器不能复用普通单题的选项和答案字段。
        return {"id": question_id, "type": "grouped" if grouped else "unknown"}

    # 提取题目内容和选项
    title_div = div_tag.find("div", class_="Zy_TItle")
    options_list = div_tag.find("ul").find_all("li") if div_tag.find("ul") else []

    # 解析题目和选项
    q_title_raw = _extract_title(title_div, font_decoder)
    # 题干里的图只用于统计与展示提示，不进入题库查询文本（图片 URL/占位符会拉低命中率）
    stem_images = q_title_raw.count(IMAGE_MARKER)
    q_title = q_title_raw.replace(IMAGE_MARKER, "").strip()
    q_options = []
    image_options = 0
    for li in options_list:
        option_text = _extract_choices(li, font_decoder)
        if IMAGE_MARKER in option_text or (li.find("img") and not option_text.replace(IMAGE_MARKER, "").strip("、.()（）A-Za-z ")):
            image_options += 1
        q_options.append(option_text)
    # 排序选项
    q_options.sort()
    q_options = '\n'.join(q_options)

    return {
        "id": question_id,
        "title": q_title,
        "options": q_options,
        "type": q_type,
        **_image_question([("题目：", title_div)], options_list, font_decoder),
        **({"legacy_image_title": _extract_title(title_div, font_decoder, include_image_urls=True)}
           if stem_images else {}),
        # 图片题信息：题干含图 / 选项含图的数量。图片无法用文本比对，
        # 上层据此避免「图片选项互相比成 100% 相似」的误判。
        "images": {
            "stem": stem_images,
            "options": image_options,
            "option_total": len(options_list),
        },
        "answerField": {
            f"answer{question_id}": "",
            f"answertype{question_id}": q_type_code,
        },
    }


def _process_reading_question(div_tag, question_id, type_code, font_decoder) -> Dict[str, Any]:
    unsupported = {"id": question_id, "type": "reading_unsupported"}
    wrapper = div_tag.select_one(".readComprehensionQues")
    if type_code != "15" or not question_id or not wrapper or wrapper.get("data") != question_id:
        return unsupported

    passage_tag = div_tag.select_one(".Zy_TItle")
    passage = passage_tag.get_text(" ", strip=True) if passage_tag else ""
    if not passage and not (passage_tag and passage_tag.find("img")):
        return unsupported
    if font_decoder:
        passage = font_decoder.decode(passage)

    children = []
    seen_items = set()
    seen_inputs = set()
    for item in wrapper.select(".readCompreHensionItem"):
        control = item.select_one("ul[qtype][itemid][data]")
        stem = item.select_one(".clear > .clearfix")
        if not control or not stem:
            return unsupported
        item_id, input_id, code = control["itemid"], control["data"], control["qtype"]
        if (not item_id or not input_id or item_id in seen_items or input_id in seen_inputs
                or code not in {"0", "1", "2", "3", "4"}):
            return unsupported
        seen_items.add(item_id)
        seen_inputs.add(input_id)

        stem_text = stem.get_text(" ", strip=True)
        if not stem_text and not stem.find("img"):
            return unsupported
        if font_decoder:
            stem_text = font_decoder.decode(stem_text)
        title = f"阅读材料：{passage}\n小题：{stem_text}"
        options = []
        option_tags = []
        blank_count = 0
        if code in {"0", "1"}:
            option_tags = control.find_all("li", recursive=False)
            options = [_extract_choices(li, font_decoder) for li in option_tags]
            if len(options) < 2 or any(not re.match(r"^[A-Z]", option) for option in options):
                return unsupported
        elif code == "2":
            blank = item.find("input", id=f"blankNum{input_id}")
            value = blank.get("value", "") if blank else ""
            if not re.fullmatch(r"[1-9][0-9]?", value):
                return unsupported
            blank_count = int(value)
            title += f"\n填空数：{blank_count}，请按顺序为每个空给出一个答案。"

        children.append({
            "id": input_id,
            "item_id": item_id,
            "type_code": code,
            "type": _get_question_type(code),
            "title": title,
            "options": "\n".join(sorted(options)),
            "blank_count": blank_count,
            **_image_question([("阅读材料：", passage_tag), ("\n小题：", stem)], option_tags, font_decoder),
            "answerField": {f"answer{input_id}": ""},
        })

    if not children:
        return unsupported
    return {
        "id": question_id,
        "type": "reading",
        "children": children,
        "answerField": {f"answertype{question_id}": type_code},
    }


def _get_question_type(type_code: str) -> str:
    """根据题型代码返回题型名称"""
    type_map = {
        "0": "single",  # 单选题
        "1": "multiple",  # 多选题
        "2": "completion",  # 填空题
        "10": "completion",  # 新版填空题
        "3": "judgement",  # 判断题
        "4": "shortanswer",  # 简答题
    }

    if type_code in type_map:
        return type_map[type_code]

    code = type_code if re.fullmatch(r"[0-9]{1,6}", type_code) else "缺失或无效"
    logger.info("未知题型代码 -> {}", code)
    return "unknown"


def _image_question(sections, options, font_decoder):
    if not any(element and element.find("img") for element in
               [*(element for _, element in sections), *options]):
        return {}

    parts = []
    labels = []

    def append_text(text):
        if not text:
            return
        if parts and parts[-1][0] == "text":
            parts[-1] = ("text", parts[-1][1] + text)
        else:
            parts.append(("text", text))

    def append_element(element):
        if element is None:
            return
        for node in element.descendants:
            if isinstance(node, NavigableString):
                if node.parent.name not in {"script", "style"}:
                    text = str(node)
                    append_text(font_decoder.decode(text) if font_decoder else text)
            elif node.name == "img":
                parts.append(("image", (node.get("data-original") or node.get("src") or "").strip()))
            elif node.name in {"br", "p", "div"} and parts:
                append_text("\n")

    for prefix, element in sections:
        append_text(prefix)
        append_element(element)
    for element in options:
        choice = _extract_choices(element, font_decoder)
        label = re.match(r"^\s*([A-Z])(?=$|[^A-Za-z])", choice)
        if label:
            labels.append(label[1])
        append_text("\n")
        visible = element.get_text(strip=True)
        visible_label = re.match(r"^\s*([A-Z])(?=$|[^A-Za-z])", visible)
        if label and (not visible_label or label[1] != visible_label[1]):
            append_text(f"{label[1]}. ")
        append_element(element)
    if len(set(labels)) != len(options):
        labels = []
    return {
        "content_parts": parts,
        "image_choice_labels": labels,
        "has_image_options": any(element.find("img") for element in options),
    }


def _extract_title(element, font_decoder=None, *, include_image_urls=False) -> str:
    """提取标题内容，支持解码加密字体"""
    if not element:
        return ""

    # 收集元素中的所有文本和图片
    content = []
    for item in element.descendants:
        if isinstance(item, NavigableString):
            content.append(item.string or "")
        elif item.name == "img":
            # 图片用统一标记占位（不要写入 src，否则题目文本会带一串 URL）
            url = (item.get("data-original") or item.get("src") or "").strip()
            content.append(f'<img src="{url}">' if include_image_urls and url else IMAGE_MARKER)

    raw_content = "".join(content)
    cleaned_content = raw_content.replace("\r", "").replace("\t", "").replace("\n", "")

    # 如果有字体解码器，进行解码
    if font_decoder:
        return font_decoder.decode(cleaned_content)

    return cleaned_content


def _extract_choices(element, font_decoder=None) -> str:
    """提取选项内容，支持解码加密字体与图片选项"""
    if not element:
        return ""

    has_image = bool(element.find("img"))
    # 提取aria-label属性值作为选项，解决#474（图片选项常常没有文本）
    choice = element.get("aria-label") or element.get_text()
    if not choice:
        # 纯图片选项：保留占位，避免被当成空选项而错位/误判
        return IMAGE_MARKER if has_image else ""

    cleaned_content = re.sub(r"[\r\t\n]", "", choice)

    if font_decoder:
        cleaned_content = font_decoder.decode(cleaned_content)

    cleaned_content = cleaned_content.strip()
    if cleaned_content.endswith("选择"):
        cleaned_content = cleaned_content[:-2].rstrip()

    # 图+文混排的选项（如“A、下图所示” + <img>）也标注出来
    if has_image and IMAGE_MARKER not in cleaned_content:
        cleaned_content = (cleaned_content + IMAGE_MARKER).strip()

    return cleaned_content
