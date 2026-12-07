# -*- coding: utf-8 -*-
"""对外统一入口：把「题库原始答案 + 选项 + 题型」求解为可提交的结果。

同时提供 chaoxing-main（Python 后端）需要的两种形态：
- `solve()`           返回结构化结果
- `to_submit_answer()` 返回可直接交给提交接口的字符串（字母串 / 文本 / 判断值）
"""

from typing import Dict, List, Optional, Sequence

from . import resolvers as R
from . import strings as S

__all__ = [
    "solve",
    "to_submit_answer",
    "normalize_type",
    "LETTERS",
]

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

_TYPE_ALIASES = {
    "single": "single",
    "单选": "single",
    "0": "single",
    "multiple": "multiple",
    "多选": "multiple",
    "1": "multiple",
    "judgement": "judgement",
    "判断": "judgement",
    "3": "judgement",
    "completion": "completion",
    "填空": "completion",
    "2": "completion",
}


def normalize_type(q_type: str) -> str:
    key = str(q_type or "").strip().lower()
    return _TYPE_ALIASES.get(key, key)


def solve(
    q_type: str,
    options: Sequence[str],
    bank_answers: Sequence[str],
    separators: Optional[List[str]] = None,
) -> Dict:
    """求解一道题。

    :param q_type: single / multiple / judgement / completion
    :param options: 选项文本列表（顺序即 A,B,C...）
    :param bank_answers: 题库返回的原始答案（可多个题库，命中即用）
    :param separators: 答案分隔符，None 使用 OCS 默认
    :return: dict(finish, letters, options/answers, type)
    """
    kind = normalize_type(q_type)
    opts = [str(o) for o in (options or [])]
    answers = [str(a) for a in (bank_answers or []) if a is not None]

    result: Dict = {"type": kind, "finish": False, "letters": [], "options": [],
                    "answers": [], "raw_answers": answers}

    if not answers:
        return result

    if kind == "judgement":
        res = R.resolve_judgement([answers], opts)
        if res.get("finish") and res.get("option") is not None:
            option = res["option"]
            idx = opts.index(option) if option in opts else 0
            result.update(finish=True, options=[option], letters=[LETTERS[idx]])
        return result

    if kind == "completion":
        blanks = len(opts) if opts else 1
        res = R.resolve_completion([answers], blanks, separators)
        if res.get("finish"):
            filled = res.get("answers") or []
            result.update(finish=True, answers=filled,
                          options=list(opts), letters=[])
        return result

    if kind == "multiple":
        res = R.resolve_multiple(answers, opts, separators)
        if res.get("finish"):
            chosen = res.get("options")
            if not chosen:
                # 纯字母兜底：plainOptions 已经是选项文本
                chosen = res.get("plainOptions") or []
            if chosen:
                idxs = sorted(opts.index(o) for o in chosen if o in opts)
                result.update(finish=True, options=list(chosen),
                              letters=[LETTERS[i] for i in idxs])
        return result

    # single（含判断题选项误判为单选的情况）
    if R.is_judgement_options(opts):
        res = R.resolve_judgement([answers], opts)
    else:
        res = R.resolve_single(answers, opts, separators)

    if res.get("finish") and res.get("option") is not None:
        option = res["option"]
        idx = opts.index(option) if option in opts else 0
        result.update(finish=True, options=[option], letters=[LETTERS[idx]])
    return result


def to_submit_answer(
    q_type: str,
    options: Sequence[str],
    bank_answers: Sequence[str],
    separators: Optional[List[str]] = None,
) -> Optional[str]:
    """返回可直接提交的答案字符串。

    - single/multiple -> 字母串（"A" / "ABD"）
    - judgement       -> "true" / "false"
    - completion      -> 以 OCS 默认分隔符 '#' 连接的文本
    """
    result = solve(q_type, options, bank_answers, separators)
    if not result["finish"]:
        return None

    kind = result["type"]
    if kind in ("single", "multiple"):
        return "".join(result["letters"]) or None
    if kind == "judgement":
        letters = result["letters"]
        return "true" if letters == ["A"] else "false"
    if kind == "completion":
        return "#".join(result["answers"]) or None
    return None
