# -*- coding: utf-8 -*-
"""OCS 文本归一化 / 答案分割的 Python 移植。

逐函数对应 `ocs/packages/core/src/core/utils/string.ts` 与
`ocs/packages/core/src/core/worker/utils.ts`，保持相同的处理顺序与正则。
"""

import json
import re
from typing import List, Optional, Sequence

__all__ = [
    "clear_string",
    "clear_string_keep_sign",
    "symbol_fallback",
    "normalize_string",
    "normalize_string_keep_sign",
    "remove_redundant",
    "linearize_latex",
    "answer_normalized_match",
    "answer_exact_match",
    "answer_similar",
    "answer_similar_with_gap",
    "disambiguate_by_sign",
    "disambiguate_by_punctuation",
    "is_plain_answer",
    "resolve_plain_answer",
    "get_order_by_char",
    "is_program_answer",
    "split_answer",
    "split_answer_by_space_safely",
    "DEFAULT_SEPARATORS",
]

DEFAULT_SEPARATORS = ["===", "#", "---", "###", "|", ";", "；"]

# 归一化时额外保留的圈码字符（对应 clearString 的默认 exclude）
_DEFAULT_EXCLUDE = "①②③④⑤⑥⑦⑧⑨"

# CJK 统一表意区（对应 JS 的 \u2E80-\u9FFF）
_CJK_CLASS = r"\u2E80-\u9FFF"

_CHINESE_PUNCT = "，。！？；：“”‘’、（）【】《》"
_LATIN_PUNCT_STRIP = re.compile(r"[,.\-!?;:'\"()\[\]<>]")
_FULLWIDTH = re.compile(r"[ａ-ｚＡ-Ｚ０-９]")


def _halfwidth(match: "re.Match") -> str:
    """全角 -> 半角（JS: charCodeAt - 0xFEE0）。"""
    return "".join(chr(ord(c) - 0xFEE0) for c in match.group(0))


def _norm_excludes(exclude: Sequence[str]) -> str:
    """把 JS 里传入的正则片段（如 '\\\\-'）还原成字面字符。"""
    out = []
    for item in exclude:
        out.append(str(item).replace("\\", ""))
    return "".join(out)


def clear_string(text: str, *exclude: str) -> str:
    """删除特殊字符、转小写，只保留英文 / 数字 / 中文（及显式排除项）。"""
    allowed_extra = _norm_excludes(exclude) + _DEFAULT_EXCLUDE
    s = (text or "").strip().lower()
    keep = set(allowed_extra)
    out = []
    for ch in s:
        code = ord(ch)
        if 0x2E80 <= code <= 0x9FFF:
            out.append(ch)
        elif "a" <= ch <= "z" or "0" <= ch <= "9":
            out.append(ch)
        elif ch in keep:
            out.append(ch)
    return "".join(out)


def clear_string_keep_sign(text: str) -> str:
    return clear_string(text, "-", "+", "−")


def symbol_fallback(text: str) -> str:
    """折叠空白 + 小写 + 全角转半角，保留全部符号。"""
    s = (text or "").strip().lower()
    s = re.sub(r"\s", "", s)
    return _FULLWIDTH.sub(_halfwidth, s)


def normalize_string(text: str) -> str:
    """去标点/空格/全角后 clearString；归一化为空时回退 symbolFallback(原文)。"""
    raw = text or ""
    s = re.sub("[%s]" % _CHINESE_PUNCT, "", raw)
    s = re.sub(r"\s", "", s)
    s = _LATIN_PUNCT_STRIP.sub("", s)
    s = _FULLWIDTH.sub(_halfwidth, s)
    s = s.replace("％", "%")
    return clear_string(s) or symbol_fallback(raw)


def normalize_string_keep_sign(text: str) -> str:
    raw = text or ""
    s = re.sub("[−–—]", "-", raw)
    s = re.sub("[%s]" % _CHINESE_PUNCT, "", s)
    s = re.sub(r"\s", "", s)
    s = _LATIN_PUNCT_STRIP.sub(lambda m: "-" if m.group(0) == "-" else "", s)
    s = _FULLWIDTH.sub(_halfwidth, s)
    s = s.replace("％", "%")
    return clear_string_keep_sign(s)


def linearize_latex(text: str) -> str:
    """轻量 LaTeX 线性化，使 \\frac{6}{7} 与 (6)/(7) 归一化后一致。"""
    if not text or "\\" not in text:
        return text or ""

    s = text
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"(\1)/(\2)", s)

    s = re.sub(r"\\sqrt\s*\[([^\]]*)\]\s*\{([^{}]*)\}", r"√[\1](\2)", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r"√(\1)", s)
    s = re.sub(r"\\times|\\cdot", "*", s)
    s = s.replace("\\div", "/")
    s = re.sub(r"\\(left|right|displaystyle|limits)\b ?", "", s)
    s = re.sub(r"\\[,;!\s]", "", s)
    s = re.sub(
        r"\\(?:mathrm|mathbf|mathit|mathbb|mathcal|boldsymbol|text|operatorname)\s*\{([^{}]*)\}",
        r"\1",
        s,
    )
    s = re.sub(r"\\([A-Za-z]+)", r"\1", s)
    s = re.sub(r"[{}]", "", s)
    return s


# 选项标签剥离：A. / A、 / A) / A: 等
_OPT_LABEL_WITH_SEP = re.compile(r"^[A-Z][^A-Za-z0-9\u2E80-\u9FFF]+([A-Za-z0-9\u2E80-\u9FFF]+)")
# 标签后直接跟纯符号内容（如 "A. <%= %>"）
_OPT_LABEL_SYMBOL_ONLY = re.compile(r"^[A-Z][.、)）:：\s]+(?=[^A-Za-z0-9\u2E80-\u9FFF])")
# A选项 / C男女平等 这类字母紧贴中文的标签
_OPT_LABEL_CJK = re.compile(r"^[A-Z]([\u2E80-\u9FFF][A-Za-z0-9\u2E80-\u9FFF]*)")


def remove_redundant(text: str) -> str:
    s = linearize_latex((text or "").strip())
    s = _OPT_LABEL_WITH_SEP.sub(r"\1", s)
    s = _OPT_LABEL_SYMBOL_ONLY.sub("", s)
    s = _OPT_LABEL_CJK.sub(r"\1", s)
    return s


def answer_normalized_match(answers: List[str], options: List[str]) -> List[str]:
    """归一化匹配：只认「答案 ⊇ 选项」或相等，按 level 降序返回原始选项文本。"""
    _answers = [normalize_string(remove_redundant(a)) for a in answers]
    _options = [normalize_string(remove_redundant(o)) for o in options]
    if not _answers:
        return []

    scored = []
    for idx, opt in enumerate(_options):
        level = 0
        if opt:
            for ans in _answers:
                if ans == opt:
                    level = 2
                    break
                if opt in ans:
                    level = 1
        if level > 0:
            scored.append((level, idx))

    scored.sort(key=lambda x: -x[0])
    return [options[idx] for _, idx in scored]


def answer_exact_match(answers: List[str], options: List[str]) -> List[str]:
    _answers = [remove_redundant(a) for a in answers]
    _options = [remove_redundant(o) for o in options]
    if not _answers:
        return []
    return [
        option
        for option in _options
        if any(a.strip() == option.strip() for a in _answers)
    ]


def answer_similar(answers: List[str], options: List[str]) -> List[dict]:
    """每个选项对答案集合的最高相似度。"""
    _answers = [
        clear_string(remove_redundant(a)) or symbol_fallback(a) for a in answers
    ]
    _options = [
        clear_string(remove_redundant(o)) or symbol_fallback(o) for o in options
    ]
    if not _answers:
        return [{"rating": 0.0, "target": ""} for _ in _options]

    from .similarity import find_best_match

    out = []
    for option in _options:
        if not option.strip():
            out.append({"rating": 0.0, "target": ""})
            continue
        out.append(find_best_match(option, _answers)["bestMatch"])
    return out


def answer_similar_with_gap(answers: List[str], options: List[str]) -> List[dict]:
    """带领先度（gap）的相似度：仅最高分项有 gap 值。"""
    ratings = answer_similar(answers, options)
    sorted_ratings = sorted((r["rating"] for r in ratings), reverse=True)
    max_rating = sorted_ratings[0] if sorted_ratings else 0.0
    second_rating = 0.0
    for value in sorted_ratings[1:]:
        if value < max_rating:
            second_rating = value
            break

    return [
        {
            "rating": r["rating"],
            "target": r["target"],
            "gap": (max_rating - second_rating) if r["rating"] == max_rating else 0.0,
        }
        for r in ratings
    ]


def disambiguate_by_sign(answers: List[str], options: List[str]) -> List[str]:
    if len(options) <= 1:
        return list(options)
    _answers = [normalize_string_keep_sign(remove_redundant(a)) for a in answers]
    strict = []
    for opt in options:
        no = normalize_string_keep_sign(remove_redundant(opt))
        if any(na == no for na in _answers):
            strict.append(opt)
    return strict if 0 < len(strict) < len(options) else []


def disambiguate_by_punctuation(answers: List[str], options: List[str]) -> List[str]:
    if len(options) <= 1:
        return list(options)
    _answers = [symbol_fallback(remove_redundant(a)) for a in answers]
    strict = []
    for opt in options:
        no = symbol_fallback(remove_redundant(opt))
        if any(na == no for na in _answers):
            strict.append(opt)
    return strict if 0 < len(strict) < len(options) else []


def is_plain_answer(answer: str) -> bool:
    """A-Z 递增、每个字母只出现一次、长度 <= 8。"""
    s = (answer or "").strip()
    if len(s) > 8 or not re.search(r"[A-Z]", s):
        return False
    counter = {}
    prev = 0
    for ch in s:
        code = ord(ch)
        if code < prev:
            return False
        prev = code
        counter[code] = counter.get(code, 0) + 1
    return all(v == 1 for v in counter.values())


def resolve_plain_answer(answer: str) -> Optional[str]:
    resolved = re.sub(r"[,，.。．、 #]", "", (answer or "").strip()).strip().upper()
    return resolved if is_plain_answer(resolved) else None


def get_order_by_char(char: str) -> int:
    if not char:
        return -1
    code = ord(char[0])
    return code - 65 if 65 <= code <= 90 else -1


_PROGRAM_STRONG = [
    r'#include\s*[<"]',
    r"#define\s+\w",
    r"#!\/",
    r"\b(?:int|void|float|double|char|long|short)\s+main\s*\(",
    r"\bfunction\s+\w+\s*\(",
    r"\bdef\s+\w+\s*\(",
    r"\bpublic\s+(?:class|static|void|int|float|double|String|final)\b",
    r"\bprivate\s+(?:class|static|void|int|float|double|String|final)\b",
    r"\bprotected\s+(?:class|static|void|int|float|double|String|final)\b",
    r"\bprintf\s*\(",
    r"\bscanf\s*\(",
    r"\bcout\s*<<",
    r"\bcin\s*>>",
    r"System\.out\.",
    r"console\.log\s*\(",
    r"\bpackage\s+[\w.]+\s*;",
    r"\bimport\s+[\w.*]+\s*;",
    r"\bclass\s+\w+\s*\{",
    r"\bstruct\s+\w+\s*\{",
]

_PROGRAM_MEDIUM = [
    r"=>",
    r"->",
    r"::",
    r"\+\+",
    r"--",
    r"[+\-*/%]=",
    r"\bnew\s+\w+\s*\(",
    r"\bfor\s*\(",
    r"\bwhile\s*\(",
    r"\bif\s*\(",
    r"\bswitch\s*\(",
    r"\btypedef\s+",
    r"\b(?:int|float|double|char|void|bool|boolean|long|short|String|auto|const|let|var)\s+\w+",
    r"\bsizeof\s*\(",
    r"\bmalloc\s*\(",
    r"\bfree\s*\(",
    r"\bcout\b",
    r"\bcin\b",
]


def is_program_answer(answer: str) -> bool:
    code = (answer or "").strip()
    if not code or not re.search(r"[;|；]", code):
        return False

    score = 0
    for pattern in _PROGRAM_STRONG:
        if re.search(pattern, code):
            score += 2
    for pattern in _PROGRAM_MEDIUM:
        if re.search(pattern, code):
            score += 1
    if "{" in code and "}" in code:
        score += 1
    if ";" in code:
        score += 1
    return score >= 2


def split_answer(answer: str, separators: Optional[List[str]] = None) -> List[str]:
    """按分隔符切分答案；JSON 数组优先；程序题不按 ; | ； 切分。"""
    s = (answer or "").strip()
    if not s:
        return []

    seps = list(separators) if separators else list(DEFAULT_SEPARATORS)
    if not separators:
        seps = list(DEFAULT_SEPARATORS)
    seps = [sep for sep in seps if sep.strip()]

    if is_program_answer(s):
        seps = [sep for sep in seps if sep not in (";", "|", "；")]

    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    except Exception:
        for sep in seps:
            if len(s.split(sep)) > 1:
                return [part.strip() for part in s.split(sep) if part.strip()]

    return [s]


def split_answer_by_space_safely(
    answer: str, max_length_ratio: int = 3
) -> Optional[List[str]]:
    """空格分隔兜底：要求分段数 2~10、语言一致、字数差别不大。"""
    parts = [p for p in re.split(r"\s+", (answer or "").strip()) if p]
    if len(parts) < 2 or len(parts) > 10:
        return None

    chinese_count = 0
    for part in parts:
        has_chinese = re.search(r"[\u4e00-\u9fa5]", part) is not None
        has_english = re.search(r"[a-zA-Z]", part) is not None
        if has_chinese and has_english:
            return None
        if has_chinese:
            chinese_count += 1

    if chinese_count not in (0, len(parts)):
        return None

    lengths = [len(p) for p in parts]
    if max(lengths) > min(lengths) * max_length_ratio:
        return None

    return parts
