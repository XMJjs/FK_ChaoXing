# -*- coding: utf-8 -*-
"""把题库返回的原始答案落到具体选项上（作业/测验共用的匹配层）。

原 ``api/base.py`` 的落位逻辑是「子序列 + difflib 相似度」两档：

    is_subsequence("TCP", "A. TCP/IP协议")  -> True   # 会误选
    best_option_by_similarity(..., 0.8)            # 标点/全角差异直接掉分

本模块改用 OCS 匹配内核（见 ``api/ocs_match``），并在进入内核前做一层
「学习通选项标签」归一化：``decode_questions_info`` 产出的选项形如
``A、北京``，而 OCS 内核的等价判定对顿号敏感，必须先剥掉 ``A、`` 这类标签。

对外能力：

- ``match_answer(q_type, options, bank_answer)``：单题落位，返回字母串/文本
- ``resolve_question(question, raw_answer)``：直接吃 decode 输出的题目 dict
- ``apply_answers(questions, raw_answers)``：批量落位 + 命中统计

约束：纯函数、无网络、无全局状态；任何异常都不外抛（落位失败返回空串，
由调用方决定是否随机兜底）。
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from api.ocs_match import is_judgement_options, resolve_judgement, to_submit_answer

__all__ = [
    "options_to_list",
    "strip_option_label",
    "match_answer",
    "resolve_question",
    "apply_answers",
    "LETTERS",
    "OPTION_LABEL_PATTERN",
]

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# 学习通选项标签：A、 A. A． A) A） A: A： A- 等
OPTION_LABEL_PATTERN = re.compile(r"^\s*[A-Za-z]\s*[、.．)）:：\-]\s*")


def strip_option_label(text: str) -> str:
    """剥掉选项行首的 ``A、``/``A.`` 等标签，保留正文。

    只剥离「单字母 + 分隔符」形式，因此 ``TCP协议``、``CPU`` 这类正文不受影响。
    """
    value = str(text or "")
    stripped = OPTION_LABEL_PATTERN.sub("", value, count=1)
    return stripped.strip() if stripped.strip() else value.strip()


def options_to_list(options: Any) -> List[str]:
    """把题目选项统一成列表（保留原始文本，含标签）。

    ``decode_questions_info`` 产出的 options 是「已排序 + 换行拼接」的字符串，
    这里同时兼容列表输入。
    """
    if options is None:
        return []
    if isinstance(options, (list, tuple)):
        return [str(item).strip() for item in options if str(item).strip()]
    text = str(options).replace("\r\n", "\n").replace("\r", "\n")
    return [line.strip() for line in text.split("\n") if line.strip()]


def match_answer(
    q_type: str,
    options: Any,
    bank_answer: Any,
    separators: Optional[List[str]] = None,
) -> str:
    """单题落位。

    :param q_type: single / multiple / judgement / completion
    :param options: 选项（换行文本 / 列表均可，可带 ``A、`` 标签）
    :param bank_answer: 题库原始答案（字符串或列表）
    :return: single/multiple -> 字母串（如 ``"AC"``）；judgement -> ``true``/``false``；
             completion -> 以 ``#`` 连接的文本；无法落位 -> ``""``
    """
    try:
        raw_options = options_to_list(options)
        # 剥标签后再交给内核：内核返回的项就是这里的下标对应项
        options_clean = [strip_option_label(option) for option in raw_options]

        if isinstance(bank_answer, (list, tuple)):
            answers = [str(item) for item in bank_answer if str(item).strip()]
        elif bank_answer is None:
            answers = []
        else:
            answers = [str(bank_answer)]
        if not answers or not any(answer.strip() for answer in answers):
            return ""

        kind = str(q_type or "").lower()
        # 单选题的选项恰好是「对/错」时，用判断题逻辑挑选项，但仍按单选提交字母
        # （题型来自 decode 的 type 字段，比 OCS 的 DOM 推断更可靠）。
        if kind == "single" and is_judgement_options(options_clean):
            judged = resolve_judgement([answers], options_clean)
            option = judged.get("option")
            if judged.get("finish") and option in options_clean:
                return LETTERS[options_clean.index(option)]
            return ""

        if kind == "completion":
            # 作业/测验的填空提交按空数用 '\n' 或 '#' 切分（见 api.base
            # split_completion_answer），此处只做格式归一，不再按“单空”合并。
            return _normalize_completion(answers)

        if kind in ("shortanswer", "essay", "简答"):
            # 简答题没有选项，题库命中就直接用原文（否则覆盖率永远算 0）
            return _normalize_completion(answers)

        # 多选：题库可能一次返回多个答案（列表 = 同一题的多段答案），
        # 先合并成一份再交给内核，才能得到 "AC" 而不是只有第一个选项。
        if kind == "multiple" and len(answers) > 1:
            answers = ["#".join(piece for piece in answers if piece)]

        # 多选：每个题库结果整体交给内核，由内核自己按分隔符切分（保持
        # “一份答案 = 一组选项”的语义，避免拆成多组后只取到一组）
        result = to_submit_answer(kind, options_clean, answers, separators)
        return result or ""
    except Exception:  # 落位失败交给调用方兜底，不中断整份作业
        return ""


def _normalize_completion(answers: Sequence[str]) -> str:
    """填空题答案归一：多行/多分隔符统一成 ``#`` 连接。"""
    pieces: List[str] = []
    for answer in answers:
        for line in str(answer).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            for piece in line.split("#"):
                piece = piece.strip()
                if piece:
                    pieces.append(piece)
    return "#".join(pieces)


def resolve_question(question: Dict[str, Any], raw_answer: Any) -> str:
    """对 ``decode_questions_info`` 里的单题做落位。"""
    if not isinstance(question, dict):
        return ""
    return match_answer(
        question.get("type", ""),
        question.get("options", ""),
        raw_answer,
    )


def apply_answers(
    questions: Sequence[Dict[str, Any]],
    raw_answers: Iterable[Any],
) -> Tuple[int, List[str]]:
    """批量落位，返回 ``(命中数, 每题答案)``。

    命中定义：落位结果非空。调用方据此计算覆盖率并决定提交/保存。
    """
    answers: List[str] = []
    hit = 0
    for question, raw in zip(questions, raw_answers):
        answer = resolve_question(question, raw)
        if answer:
            hit += 1
        answers.append(answer)
    return hit, answers
